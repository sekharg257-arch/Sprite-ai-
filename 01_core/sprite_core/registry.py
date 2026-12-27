from __future__ import annotations

from typing import Generic, TypeVar

T = TypeVar("T")


class PortRegistry(Generic[T]):
    """Isolated typed registry per port category (OpenJarvis pattern)."""

    def __init__(self, category: str) -> None:
        self.category = category
        self._items: dict[str, T] = {}

    def register(self, name: str, instance: T) -> None:
        key = name.strip().lower()
        if not key:
            raise ValueError(f"{self.category} registry key cannot be empty")
        self._items[key] = instance

    def get(self, name: str) -> T:
        key = name.strip().lower()
        if key not in self._items:
            raise KeyError(f"{self.category} adapter '{key}' is not registered")
        return self._items[key]

    def contains(self, name: str) -> bool:
        return name.strip().lower() in self._items

    def names(self) -> list[str]:
        return sorted(self._items.keys())


class SpriteRegistries:
    """Single container holding strictly isolated registries for all 7 ports."""

    def __init__(self) -> None:
        self.models: PortRegistry[object] = PortRegistry("ModelPort")
        self.memory: PortRegistry[object] = PortRegistry("MemoryPort")
        self.desktop: PortRegistry[object] = PortRegistry("DesktopPort")
        self.browser: PortRegistry[object] = PortRegistry("BrowserPort")
        self.exec: PortRegistry[object] = PortRegistry("ExecPort")
        self.voice: PortRegistry[object] = PortRegistry("VoicePort")
        self.channels: PortRegistry[object] = PortRegistry("ChannelPort")
