from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Optional

from app import db
from app.models import AgentType, EventEnvelope


class EventBus:
    """Append-only SQLite event log paired with per-mission asyncio pub/sub queues."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._subscribers: dict[str, set[asyncio.Queue[EventEnvelope]]] = defaultdict(set)

    def publish(
        self,
        mission_id: str,
        event_type: str,
        agent: AgentType,
        data: dict[str, Any],
        ts: Optional[str] = None,
    ) -> EventEnvelope:
        event = db.append_event(
            db_path=self.db_path,
            mission_id=mission_id,
            event_type=event_type,
            agent=agent,
            data=data,
            ts=ts,
        )

        if event_type == "mission_done":
            db.update_mission_status(self.db_path, mission_id, "completed")
        elif event_type == "mission_escalated":
            db.update_mission_status(self.db_path, mission_id, "escalated")

        for queue in list(self._subscribers.get(mission_id, ())):
            queue.put_nowait(event)

        return event

    def subscribe(
        self,
        mission_id: str,
        after_seq: int = 0,
    ) -> tuple[list[EventEnvelope], asyncio.Queue[EventEnvelope]]:
        queue: asyncio.Queue[EventEnvelope] = asyncio.Queue()
        self._subscribers[mission_id].add(queue)
        backlog = db.get_events_since(self.db_path, mission_id, after_seq=after_seq)
        return backlog, queue

    def unsubscribe(self, mission_id: str, queue: asyncio.Queue[EventEnvelope]) -> None:
        subs = self._subscribers.get(mission_id)
        if subs and queue in subs:
            subs.remove(queue)
            if not subs:
                self._subscribers.pop(mission_id, None)
