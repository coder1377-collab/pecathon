from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.auth import hash_password
from app.models import (
    AgentType,
    EventEnvelope,
    MissionStatus,
    MissionSummary,
    TokenLedgerEntry,
    UserProfile,
)

_WRITE_LOCK = threading.Lock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def default_user_tokens() -> int:
    try:
        return max(1_000, int(os.getenv("DEFAULT_USER_TOKENS", "150000")))
    except ValueError:
        return 150_000


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'System Operator',
                    token_balance INTEGER NOT NULL DEFAULT 150000,
                    token_limit INTEGER NOT NULL DEFAULT 150000,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    repo TEXT NOT NULL DEFAULT 'target-repo',
                    repo_url TEXT,
                    user_id TEXT,
                    tokens_reserved INTEGER NOT NULL DEFAULT 0,
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    llm_provider TEXT,
                    diff_text TEXT NOT NULL DEFAULT '',
                    files_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    mission_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    ts TEXT NOT NULL,
                    type TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    PRIMARY KEY (mission_id, seq),
                    FOREIGN KEY (mission_id) REFERENCES missions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS token_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    mission_id TEXT,
                    delta INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_events_mission_seq
                    ON events (mission_id, seq);

                CREATE INDEX IF NOT EXISTS idx_ledger_user
                    ON token_ledger (user_id, id DESC);
                """
            )
            _ensure_column(conn, "missions", "repo_url", "TEXT")
            _ensure_column(conn, "missions", "user_id", "TEXT")
            _ensure_column(conn, "missions", "tokens_reserved", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "missions", "tokens_used", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "missions", "llm_provider", "TEXT")
            _ensure_column(conn, "missions", "files_json", "TEXT NOT NULL DEFAULT '[]'")

            # Seed default operator account if no users exist yet
            count_row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
            if int(count_row["c"]) == 0:
                now = utc_now_iso()
                initial_tokens = default_user_tokens()
                seed_pw = os.getenv("DEFAULT_OPERATOR_PASSWORD", "temple-night-2026")
                conn.execute(
                    """
                    INSERT INTO users (id, email, name, password_hash, role, token_balance, token_limit, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "usr_lead_01",
                        "operator@devpilot.ai",
                        "Lead Architect",
                        hash_password(seed_pw),
                        "System Operator",
                        initial_tokens,
                        initial_tokens,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO token_ledger (user_id, mission_id, delta, reason, created_at)
                    VALUES (?, NULL, ?, ?, ?)
                    """,
                    ("usr_lead_01", initial_tokens, "Initial account token grant", now),
                )

            conn.commit()
        finally:
            conn.close()


def _row_to_user(row: sqlite3.Row) -> UserProfile:
    return UserProfile(
        id=str(row["id"]),
        email=str(row["email"]),
        name=str(row["name"]),
        role=str(row["role"]),
        tokenBalance=int(row["token_balance"]),
        tokenLimit=int(row["token_limit"]),
        createdAt=str(row["created_at"]),
    )


def create_user(
    db_path: str,
    email: str,
    password: str,
    name: Optional[str] = None,
    role: str = "System Operator",
) -> UserProfile:
    now = utc_now_iso()
    clean_email = email.strip().lower()
    display_name = (name or clean_email.split("@")[0] or "Operator").strip()
    if display_name:
        display_name = display_name[0].upper() + display_name[1:]
    user_id = f"usr_{uuid.uuid4().hex[:10]}"
    initial_tokens = default_user_tokens()
    pw_hash = hash_password(password)

    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            existing = conn.execute("SELECT id FROM users WHERE email = ?", (clean_email,)).fetchone()
            if existing:
                raise ValueError("An account with this email already exists")

            conn.execute(
                """
                INSERT INTO users (id, email, name, password_hash, role, token_balance, token_limit, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, clean_email, display_name, pw_hash, role, initial_tokens, initial_tokens, now, now),
            )
            conn.execute(
                """
                INSERT INTO token_ledger (user_id, mission_id, delta, reason, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (user_id, initial_tokens, "Initial account token grant", now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            assert row is not None
            return _row_to_user(row)
        finally:
            conn.close()


def get_user_with_hash_by_email(db_path: str, email: str) -> Optional[tuple[UserProfile, str]]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        if not row:
            return None
        return _row_to_user(row), str(row["password_hash"])
    finally:
        conn.close()


def get_user_by_id(db_path: str, user_id: str) -> Optional[UserProfile]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row) if row else None
    finally:
        conn.close()


def get_user_ledger(db_path: str, user_id: str, limit: int = 30) -> list[TokenLedgerEntry]:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, mission_id, delta, reason, created_at
            FROM token_ledger
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [
            TokenLedgerEntry(
                id=int(r["id"]),
                missionId=r["mission_id"],
                delta=int(r["delta"]),
                reason=str(r["reason"]),
                createdAt=str(r["created_at"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def reserve_user_tokens(db_path: str, user_id: str, mission_id: str, amount: int) -> int:
    """Reserve up to `amount` tokens from user's balance. Returns actual reserved amount."""
    if amount <= 0:
        return 0
    now = utc_now_iso()
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT token_balance FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return 0
            balance = int(row["token_balance"])
            reserved = min(balance, amount)
            if reserved <= 0:
                return 0
            new_balance = balance - reserved
            conn.execute(
                "UPDATE users SET token_balance = ?, updated_at = ? WHERE id = ?",
                (new_balance, now, user_id),
            )
            conn.execute(
                "UPDATE missions SET tokens_reserved = tokens_reserved + ?, updated_at = ? WHERE id = ?",
                (reserved, now, mission_id),
            )
            conn.execute(
                """
                INSERT INTO token_ledger (user_id, mission_id, delta, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, mission_id, -reserved, f"Token escrow reserved for {mission_id}", now),
            )
            conn.commit()
            return reserved
        finally:
            conn.close()


def settle_user_tokens(db_path: str, user_id: str, mission_id: str, actual_used: int) -> int:
    """Refund unused reserved tokens (or deduct small overage up to balance). Returns new balance."""
    now = utc_now_iso()
    safe_used = max(0, int(actual_used))
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            u_row = conn.execute("SELECT token_balance FROM users WHERE id = ?", (user_id,)).fetchone()
            m_row = conn.execute("SELECT tokens_reserved FROM missions WHERE id = ?", (mission_id,)).fetchone()
            if not u_row or not m_row:
                return 0

            balance = int(u_row["token_balance"])
            reserved = int(m_row["tokens_reserved"])

            refund = reserved - safe_used
            new_balance = max(0, balance + refund)
            actual_delta = new_balance - balance

            conn.execute(
                "UPDATE users SET token_balance = ?, updated_at = ? WHERE id = ?",
                (new_balance, now, user_id),
            )
            conn.execute(
                "UPDATE missions SET tokens_used = ?, updated_at = ? WHERE id = ?",
                (safe_used, now, mission_id),
            )
            if actual_delta != 0:
                reason = (
                    f"Refunded unused reserved tokens for {mission_id} (used {safe_used:,} of {reserved:,})"
                    if actual_delta > 0
                    else f"Settled token overage for {mission_id} (used {safe_used:,})"
                )
                conn.execute(
                    """
                    INSERT INTO token_ledger (user_id, mission_id, delta, reason, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (user_id, mission_id, actual_delta, reason, now),
                )
            conn.commit()
            return new_balance
        finally:
            conn.close()


def create_mission(
    db_path: str,
    mission_id: str,
    title: str,
    objective: str,
    repo: str = "target-repo",
    status: MissionStatus = "active",
    diff_text: str = "",
    user_id: Optional[str] = None,
    llm_provider: Optional[str] = None,
    repo_url: Optional[str] = None,
) -> MissionSummary:
    now = utc_now_iso()
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO missions (id, title, objective, status, repo, repo_url, user_id, tokens_reserved, tokens_used, llm_provider, diff_text, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                """,
                (mission_id, title, objective, status, repo, repo_url, user_id, llm_provider, diff_text, now, now),
            )
            conn.commit()
        finally:
            conn.close()
    return MissionSummary(
        id=mission_id,
        title=title,
        objective=objective,
        status=status,
        repo=repo,
        repo_url=repo_url,
        user_id=user_id,
        tokens_reserved=0,
        tokens_used=0,
        llm_provider=llm_provider,
        created_at=now,
        updated_at=now,
    )


def get_mission(db_path: str, mission_id: str) -> Optional[MissionSummary]:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, title, objective, status, repo, repo_url, user_id, tokens_reserved, tokens_used, llm_provider, created_at, updated_at
            FROM missions
            WHERE id = ?
            """,
            (mission_id,),
        ).fetchone()
        if not row:
            return None
        return MissionSummary(**dict(row))
    finally:
        conn.close()


def list_missions(db_path: str, user_id: Optional[str] = None) -> list[MissionSummary]:
    conn = _connect(db_path)
    try:
        if user_id:
            rows = conn.execute(
                """
                SELECT id, title, objective, status, repo, repo_url, user_id, tokens_reserved, tokens_used, llm_provider, created_at, updated_at
                FROM missions
                WHERE user_id = ? OR user_id IS NULL
                ORDER BY created_at DESC, rowid DESC
                """,
                (user_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, title, objective, status, repo, repo_url, user_id, tokens_reserved, tokens_used, llm_provider, created_at, updated_at
                FROM missions
                ORDER BY created_at DESC, rowid DESC
                """
            ).fetchall()
        return [MissionSummary(**dict(r)) for r in rows]
    finally:
        conn.close()


def update_mission_status(db_path: str, mission_id: str, status: MissionStatus) -> None:
    now = utc_now_iso()
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                "UPDATE missions SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, mission_id),
            )
            conn.commit()
        finally:
            conn.close()


def update_mission_tokens_used(db_path: str, mission_id: str, tokens_used: int) -> None:
    now = utc_now_iso()
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                "UPDATE missions SET tokens_used = ?, updated_at = ? WHERE id = ?",
                (max(0, int(tokens_used)), now, mission_id),
            )
            conn.commit()
        finally:
            conn.close()


def update_mission_diff(db_path: str, mission_id: str, diff_text: str) -> None:
    now = utc_now_iso()
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                "UPDATE missions SET diff_text = ?, updated_at = ? WHERE id = ?",
                (diff_text, now, mission_id),
            )
            conn.commit()
        finally:
            conn.close()


def get_mission_diff(db_path: str, mission_id: str) -> str:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT diff_text FROM missions WHERE id = ?",
            (mission_id,),
        ).fetchone()
        return str(row["diff_text"]) if row else ""
    finally:
        conn.close()


def update_mission_files(db_path: str, mission_id: str, files: list[dict[str, Any]]) -> None:
    now = utc_now_iso()
    encoded = json.dumps(files, ensure_ascii=False)
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                "UPDATE missions SET files_json = ?, updated_at = ? WHERE id = ?",
                (encoded, now, mission_id),
            )
            conn.commit()
        finally:
            conn.close()


def get_mission_files(db_path: str, mission_id: str) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT files_json FROM missions WHERE id = ?",
            (mission_id,),
        ).fetchone()
        if not row or not row["files_json"]:
            return []
        return json.loads(row["files_json"])
    finally:
        conn.close()


def append_event(
    db_path: str,
    mission_id: str,
    event_type: str,
    agent: AgentType,
    data: dict[str, Any],
    ts: Optional[str] = None,
) -> EventEnvelope:
    timestamp = ts or utc_now_iso()
    data_json = json.dumps(data, ensure_ascii=False)
    with _WRITE_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM events WHERE mission_id = ?",
                (mission_id,),
            ).fetchone()
            next_seq = int(row["max_seq"]) + 1
            conn.execute(
                """
                INSERT INTO events (mission_id, seq, ts, type, agent, data_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (mission_id, next_seq, timestamp, event_type, agent, data_json),
            )
            conn.execute(
                "UPDATE missions SET updated_at = ? WHERE id = ?",
                (timestamp, mission_id),
            )
            conn.commit()
        finally:
            conn.close()

    return EventEnvelope(
        id=next_seq,
        ts=timestamp,
        type=event_type,
        agent=agent,
        data=data,
    )


def get_events_since(
    db_path: str,
    mission_id: str,
    after_seq: int = 0,
) -> list[EventEnvelope]:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT seq, ts, type, agent, data_json
            FROM events
            WHERE mission_id = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (mission_id, after_seq),
        ).fetchall()
        return [
            EventEnvelope(
                id=int(r["seq"]),
                ts=r["ts"],
                type=r["type"],
                agent=r["agent"],
                data=json.loads(r["data_json"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def next_mission_id(db_path: str) -> str:
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT id FROM missions").fetchall()
        max_num = 0
        for r in rows:
            mid = str(r["id"])
            if mid.startswith("mission_"):
                suffix = mid.split("mission_", 1)[1]
                if suffix.isdigit():
                    max_num = max(max_num, int(suffix))
        return f"mission_{max_num + 1:03d}"
    finally:
        conn.close()
