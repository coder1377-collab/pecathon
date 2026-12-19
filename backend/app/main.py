from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse

from app import db
from app.auth import (
    create_access_token,
    decode_access_token,
    is_email_allowed,
    verify_password,
)
from app.event_bus import EventBus
from app.llm.base import RuntimeLLMConfig
from app.tools import derive_repo_label, is_git_url
from app.models import (
    ApprovalRequest,
    AuthLoginRequest,
    AuthSignupRequest,
    AuthTokenResponse,
    ClarificationRequest,
    InstructionRequest,
    MissionCreateRequest,
    MissionSummary,
    TokenLedgerEntry,
    UserProfile,
)
from app.orchestrator import MissionOrchestrator

BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_DIR / ".env")


def _resolve_db_path() -> str:
    raw = os.getenv("DEVPILOT_DB_PATH", "devpilot.db")
    p = Path(raw)
    if not p.is_absolute():
        p = BACKEND_DIR / p
    return str(p)


DB_PATH = _resolve_db_path()
event_bus = EventBus(DB_PATH)
orchestrator = MissionOrchestrator(DB_PATH, event_bus)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db(DB_PATH)
    orchestrator.ensure_seed_mission()
    try:
        yield
    finally:
        await orchestrator.shutdown()


app = FastAPI(title="DevPilot Backend", version="0.2.0", lifespan=lifespan)

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://localhost:3001").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _extract_bearer_token(
    authorization: Optional[str] = Header(default=None),
    token_query: Optional[str] = Query(default=None, alias="token"),
) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    if token_query and token_query.strip():
        return token_query.strip()
    return None


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token_query: Optional[str] = Query(default=None, alias="token"),
) -> UserProfile:
    raw_token = _extract_bearer_token(authorization=authorization, token_query=token_query)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Sign in at /auth/login or /auth/signup.",
        )
    payload = decode_access_token(raw_token)
    user_id = str(payload["sub"])
    user = db.get_user_by_id(DB_PATH, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account no longer exists")
    return user


def _check_mission_access(mission: MissionSummary, user: UserProfile) -> None:
    if mission.user_id and mission.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have access to this mission")


@app.get("/health")
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "llm_provider": os.getenv("LLM_PROVIDER", "gemini"),
        "providers": ["gemini", "groq"],
    }


@app.post("/auth/signup", response_model=AuthTokenResponse, status_code=201)
async def auth_signup(payload: AuthSignupRequest) -> AuthTokenResponse:
    if not is_email_allowed(payload.email):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Signups are restricted to invited accounts.",
        )
    try:
        user = db.create_user(
            db_path=DB_PATH,
            email=payload.email,
            password=payload.password,
            name=payload.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    token = create_access_token(user.id, user.email)
    return AuthTokenResponse(accessToken=token, user=user)


@app.post("/auth/login", response_model=AuthTokenResponse)
async def auth_login(payload: AuthLoginRequest) -> AuthTokenResponse:
    found = db.get_user_with_hash_by_email(DB_PATH, payload.email)
    if not found:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    user, pw_hash = found
    if not verify_password(payload.password, pw_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    token = create_access_token(user.id, user.email)
    return AuthTokenResponse(accessToken=token, user=user)


@app.get("/auth/me", response_model=UserProfile)
async def auth_me(user: UserProfile = Depends(get_current_user)) -> UserProfile:
    return user


@app.get("/auth/ledger", response_model=list[TokenLedgerEntry])
async def auth_ledger(user: UserProfile = Depends(get_current_user)) -> list[TokenLedgerEntry]:
    return db.get_user_ledger(DB_PATH, user.id)


@app.get("/missions", response_model=list[MissionSummary])
async def list_missions(user: UserProfile = Depends(get_current_user)) -> list[MissionSummary]:
    return db.list_missions(DB_PATH, user_id=user.id)


@app.post("/missions", response_model=MissionSummary, status_code=201)
async def create_mission(
    payload: MissionCreateRequest,
    user: UserProfile = Depends(get_current_user),
    x_llm_provider: Optional[str] = Header(default=None, alias="X-LLM-Provider"),
    x_llm_api_key: Optional[str] = Header(default=None, alias="X-LLM-Api-Key"),
    x_llm_model: Optional[str] = Header(default=None, alias="X-LLM-Model"),
    x_github_token: Optional[str] = Header(default=None, alias="X-GitHub-Token"),
) -> MissionSummary:
    chosen_provider = (x_llm_provider or os.getenv("LLM_PROVIDER", "gemini")).strip().lower()
    if chosen_provider not in ("gemini", "groq", "mock"):
        raise HTTPException(status_code=400, detail="Unsupported provider. Use 'gemini' or 'groq'.")

    byok_key = x_llm_api_key.strip() if x_llm_api_key else None
    byok_model = x_llm_model.strip() if x_llm_model else None

    if not byok_key and user.tokenBalance <= 0:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Your account token balance is 0. Supply a personal Gemini or Groq BYOK API key to continue.",
        )

    mission_id = db.next_mission_id(DB_PATH)
    submitted_repo = payload.repoUrl.strip() if payload.repoUrl else ""
    if submitted_repo:
        if not is_git_url(submitted_repo):
            p = Path(submitted_repo)
            if not p.exists() or not p.is_dir():
                raise HTTPException(
                    status_code=400,
                    detail="Repository link must be an https:// git URL or an existing local directory path.",
                )
        repo_target = submitted_repo
    else:
        repo_target = os.getenv("TARGET_REPO_PATH", "").strip()

    repo_label = derive_repo_label(repo_target) if repo_target else "acme-corp/billing-service"

    mission = db.create_mission(
        db_path=DB_PATH,
        mission_id=mission_id,
        title=payload.title.strip(),
        objective=payload.objective.strip(),
        repo=repo_label,
        repo_url=repo_target or None,
        status="active",
        user_id=user.id,
        llm_provider=chosen_provider,
    )

    # BYOK key stays strictly in-memory inside the task; never stored in SQLite or logs
    runtime_cfg = RuntimeLLMConfig(
        provider=chosen_provider,
        api_key=byok_key,
        model=byok_model,
    )
    orchestrator.start_mission(
        mission_id=mission.id,
        title=mission.title,
        objective=mission.objective,
        user_id=user.id,
        llm_config=runtime_cfg,
        repo_url=repo_target or None,
        github_token=x_github_token.strip() if x_github_token else None,
    )
    return mission


@app.get("/missions/{mission_id}/events")
async def stream_mission_events(
    request: Request,
    mission_id: str,
    user: UserProfile = Depends(get_current_user),
    last_event_id_header: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    last_event_id_query: Optional[int] = Query(default=None, alias="last_event_id"),
) -> StreamingResponse:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)

    after_seq = 0
    if last_event_id_header is not None:
        try:
            after_seq = max(0, int(last_event_id_header.strip()))
        except ValueError:
            after_seq = 0
    elif last_event_id_query is not None:
        after_seq = max(0, last_event_id_query)

    orchestrator.ensure_started_if_empty(mission_id)

    async def event_generator() -> AsyncGenerator[str, None]:
        backlog, queue = event_bus.subscribe(mission_id, after_seq=after_seq)
        last_sent_id = after_seq
        try:
            for ev in backlog:
                if ev.id <= last_sent_id:
                    continue
                last_sent_id = ev.id
                yield f"id: {ev.id}\ndata: {json.dumps(ev.model_dump(), ensure_ascii=False)}\n\n"

            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    if ev.id <= last_sent_id:
                        continue
                    last_sent_id = ev.id
                    yield f"id: {ev.id}\ndata: {json.dumps(ev.model_dump(), ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            event_bus.unsubscribe(mission_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/missions/{mission_id}/approval")
async def post_approval(
    mission_id: str,
    payload: ApprovalRequest,
    user: UserProfile = Depends(get_current_user),
) -> dict[str, object]:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)
    resolved_gate = orchestrator.submit_approval(mission_id, payload)
    return {"ok": True, "resolvedGate": resolved_gate}


@app.post("/missions/{mission_id}/clarification")
async def post_clarification(
    mission_id: str,
    payload: ClarificationRequest,
    user: UserProfile = Depends(get_current_user),
) -> dict[str, bool]:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)
    orchestrator.submit_clarification(mission_id, payload.questionId, payload.answer)
    return {"ok": True}


@app.post("/missions/{mission_id}/instructions")
async def post_instruction(
    mission_id: str,
    payload: InstructionRequest,
    user: UserProfile = Depends(get_current_user),
) -> dict[str, bool]:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)
    orchestrator.submit_instruction(mission_id, payload.instruction)
    return {"ok": True}


@app.get("/missions/{mission_id}/diff", response_class=PlainTextResponse)
async def get_diff(
    mission_id: str,
    user: UserProfile = Depends(get_current_user),
) -> str:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)
    return db.get_mission_diff(DB_PATH, mission_id)


@app.get("/missions/{mission_id}/files")
async def get_mission_files(
    mission_id: str,
    user: UserProfile = Depends(get_current_user),
) -> dict[str, object]:
    mission = db.get_mission(DB_PATH, mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found")
    _check_mission_access(mission, user)
    return {
        "missionId": mission_id,
        "repo": mission.repo,
        "files": db.get_mission_files(DB_PATH, mission_id),
    }
