from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from pathlib import Path

import httpx


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_auth_token_wallet_sse_replay_and_byok(tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[1]
    port = _free_port()
    env = os.environ.copy()
    env["DEVPILOT_DB_PATH"] = str(tmp_path / "sse_auth_test.db")
    env["LLM_PROVIDER"] = "mock"
    env["TARGET_REPO_PATH"] = ""
    env["MOCK_EVENT_DELAY_SECONDS"] = "0.01"
    env["AUTH_SECRET"] = "test-secret-key"

    proc = subprocess.Popen(
        [str(backend_dir / ".venv" / "bin" / "uvicorn"), "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(backend_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base, timeout=15.0, trust_env=False) as client:
            for _ in range(50):
                try:
                    if client.get("/health").status_code == 200:
                        break
                except Exception:
                    time.sleep(0.1)
            else:
                raise RuntimeError("uvicorn failed to start")

            # Unauthenticated /missions must return 401
            assert client.get("/missions").status_code == 401

            # Sign up a new user with initial token wallet
            signup = client.post(
                "/auth/signup",
                json={"email": "alice@example.com", "password": "secret-password", "name": "Alice"},
            )
            assert signup.status_code == 201, signup.text
            token = signup.json()["accessToken"]
            initial_balance = signup.json()["user"]["tokenBalance"]
            assert initial_balance == 150000
            headers = {"Authorization": f"Bearer {token}"}

            # Create mission using wallet tokens
            r = client.post("/missions", headers=headers, json={"title": "SSE Auth Test", "objective": "Test Last-Event-ID"})
            assert r.status_code == 201
            mid = r.json()["id"]

            seen = []
            with client.stream("GET", f"/missions/{mid}/events?token={token}") as resp:
                assert resp.status_code == 200
                current_id = None
                for line in resp.iter_lines():
                    if line.startswith("id: "):
                        current_id = int(line[4:])
                    elif line.startswith("data: "):
                        ev = json.loads(line[6:])
                        assert ev["id"] == current_id
                        seen.append(ev)
                        if ev["type"] == "approval_requested":
                            # Approve Balanced checkpoints (PLAN-001, SEC-GATE-001, APP-001)
                            app_id = ev["data"]["approvalId"]
                            client.post(
                                f"/missions/{mid}/approval",
                                headers=headers,
                                json={"approvalId": app_id, "decision": "approved", "notes": "OK"},
                            )
                        if ev["type"] == "mission_done":
                            break

            # Replay after id=3 -> first replayed event must be id=4
            replayed = []
            with client.stream("GET", f"/missions/{mid}/events", headers={**headers, "Last-Event-ID": "3"}) as resp:
                for line in resp.iter_lines():
                    if line.startswith("data: "):
                        ev = json.loads(line[6:])
                        replayed.append(ev)
                        if ev["id"] >= seen[-1]["id"]:
                            break
            assert replayed[0]["id"] == 4
            assert len(replayed) == len(seen) - 3

            # Token wallet balance should reflect deduction of only actual tokens used
            me = client.get("/auth/me", headers=headers).json()
            assert 0 < me["tokenBalance"] < initial_balance
            ledger = client.get("/auth/ledger", headers=headers).json()
            assert len(ledger) >= 3  # initial grant + escrow reserve + refund settlement
            files_resp = client.get(f"/missions/{mid}/files", headers=headers)
            assert files_resp.status_code == 200
            assert files_resp.json()["missionId"] == mid

            # BYOK mission should not deduct from wallet balance
            balance_before_byok = me["tokenBalance"]
            r_byok = client.post(
                "/missions",
                headers={**headers, "X-LLM-Provider": "mock", "X-LLM-Api-Key": "byok-demo-key"},
                json={"title": "BYOK Mission", "objective": "Zero wallet deduction"},
            )
            assert r_byok.status_code == 201
            mid_byok = r_byok.json()["id"]
            with client.stream("GET", f"/missions/{mid_byok}/events?token={token}") as resp:
                for line in resp.iter_lines():
                    if line.startswith("data: "):
                        ev = json.loads(line[6:])
                        if ev["type"] == "approval_requested":
                            client.post(
                                f"/missions/{mid_byok}/approval",
                                headers=headers,
                                json={"approvalId": ev["data"]["approvalId"], "decision": "approved"},
                            )
                        if ev["type"] == "mission_done":
                            assert ev["data"]["byok"] is True
                            break
            me_after_byok = client.get("/auth/me", headers=headers).json()
            assert me_after_byok["tokenBalance"] == balance_before_byok
    finally:
        proc.terminate()
        proc.wait(timeout=5)
