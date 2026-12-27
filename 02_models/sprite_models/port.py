from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any


class ModelPort(ABC):
    """Unified inference port matching OpenJarvis engines/base.py contract."""

    @abstractmethod
    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str: ...

    @abstractmethod
    def stream(self, messages: list[dict[str, str]], **kwargs: Any) -> AsyncIterator[str]: ...

    @abstractmethod
    async def list_models(self) -> list[str]: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    def estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4) if text else 0
