from __future__ import annotations

from typing import Any


def build_mem0_config(
    data_dir: str,
    *,
    llm_model: str = "qwen3.5:2b",
    embed_model: str = "nomic-embed-text",
) -> dict[str, Any]:
    """Build verified local-only Mem0 Memory.from_config dict (Chroma + Ollama)."""
    return {
        "history_db_path": f"{data_dir}/mem0_history.db",
        "llm": {
            "provider": "ollama",
            "config": {"model": llm_model, "temperature": 0.1, "max_tokens": 2000},
        },
        "embedder": {
            "provider": "ollama",
            "config": {"model": embed_model},
        },
        "vector_store": {
            "provider": "chroma",
            "config": {"collection_name": "sprite_memories", "path": f"{data_dir}/chroma_db"},
        },
    }


def try_build_local_mem0(data_dir: str, **kwargs: Any) -> Any:
    """Instantiate Mem0 Memory only if optional mem0ai + chromadb extra is installed."""
    from mem0 import Memory

    return Memory.from_config(build_mem0_config(data_dir, **kwargs))
