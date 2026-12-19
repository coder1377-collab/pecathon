from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

AgentType = Literal["shogun", "samurai", "sentinel", "shadow", "orchestrator"]
MissionStatus = Literal["active", "completed", "escalated"]


class AuthSignupRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=6, max_length=200)
    name: Optional[str] = Field(default=None, max_length=120)


class AuthLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=1, max_length=200)


class UserProfile(BaseModel):
    id: str
    email: str
    name: str
    role: str
    tokenBalance: int
    tokenLimit: int
    createdAt: str


class AuthTokenResponse(BaseModel):
    accessToken: str
    tokenType: Literal["bearer"] = "bearer"
    user: UserProfile


class TokenLedgerEntry(BaseModel):
    id: int
    missionId: Optional[str] = None
    delta: int
    reason: str
    createdAt: str


class MissionCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    objective: str = Field(..., min_length=1, max_length=4000)
    repoUrl: Optional[str] = Field(default=None, max_length=500)


class MissionSummary(BaseModel):
    id: str
    title: str
    objective: str
    status: MissionStatus
    repo: str
    repo_url: Optional[str] = None
    user_id: Optional[str] = None
    tokens_reserved: int = 0
    tokens_used: int = 0
    llm_provider: Optional[str] = None
    created_at: str
    updated_at: str


class ApprovalRequest(BaseModel):
    approvalId: str
    decision: Literal["approved", "rejected"]
    notes: Optional[str] = None


class ClarificationRequest(BaseModel):
    questionId: str
    answer: str = Field(..., min_length=1)


class InstructionRequest(BaseModel):
    instruction: str = Field(..., min_length=1)


class PlanTask(BaseModel):
    id: str
    title: str
    status: Literal["pending", "in_progress", "completed", "failed"]
    assignee: AgentType


class BudgetUpdateData(BaseModel):
    used: int
    total: int
    calls: int
    maxCalls: int
    warning: bool = False
    provider: Optional[str] = None
    byok: bool = False
    walletBalance: Optional[int] = None


class EventEnvelope(BaseModel):
    id: int
    ts: str
    type: str
    agent: AgentType
    data: dict[str, Any]
