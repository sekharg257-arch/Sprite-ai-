from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class MemoryPort(ABC):
    """Unified repository interface over L1 buffer, L2 SQLite/FTS5 facts, and L3 vector RAG."""

    @abstractmethod
    def remember_fact(
        self,
        user_id: str,
        category: str,
        key: str,
        value: str,
        *,
        source: str = "user",
        source_trust: str = "user",
    ) -> dict[str, Any]: ...

    @abstractmethod
    def search_facts(self, query: str, *, user_id: str = "owner", limit: int = 5) -> list[dict[str, Any]]: ...

    @abstractmethod
    def forget_fact(self, user_id: str, category: str, key: str) -> bool: ...

    @abstractmethod
    def log_audit(
        self,
        tool_name: str,
        risk_tier: int,
        decision: str,
        *,
        proposal_id: str = "",
        args_sha256: str = "",
        result: str = "",
    ) -> str: ...
