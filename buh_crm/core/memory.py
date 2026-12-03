from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class ChatTurn:
    role: str  # "user" | "bot"
    text: str
    ts: float


class ChatMemoryStore:
    """Short-term per-user conversation memory so the AI keeps multi-turn context."""

    def __init__(self, max_turns: int = 10, ttl_seconds: int = 1800) -> None:
        self._max_turns = max_turns
        self._ttl_seconds = ttl_seconds
        self._history: dict[int, deque[ChatTurn]] = {}

    def _prune(self, user_id: int) -> deque[ChatTurn]:
        buf = self._history.get(user_id)
        if buf is None:
            return deque()
        cutoff = time.monotonic() - self._ttl_seconds
        while buf and buf[0].ts < cutoff:
            buf.popleft()
        return buf

    def add(self, user_id: int, role: str, text: str) -> None:
        cleaned = " ".join(text.strip().split())
        if not cleaned:
            return
        if len(cleaned) > 320:
            cleaned = cleaned[:317] + "..."
        buf = self._history.setdefault(user_id, deque(maxlen=self._max_turns))
        self._prune(user_id)
        buf.append(ChatTurn(role=role, text=cleaned, ts=time.monotonic()))

    def get_history(self, user_id: int) -> list[dict[str, str]]:
        buf = self._prune(user_id)
        return [{"role": t.role, "text": t.text} for t in buf]

    def clear(self, user_id: int) -> None:
        self._history.pop(user_id, None)
