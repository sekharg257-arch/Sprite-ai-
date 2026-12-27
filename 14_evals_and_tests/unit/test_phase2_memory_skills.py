from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sprite_memory.doc_rag import DocRAG, chunk_document, embed_text_local
from sprite_memory.mem0_store import build_mem0_config
from sprite_memory.store import SessionBuffer, ThreeTierMemory
from sprite_skills.indexer import index_skills, parse_skill_frontmatter
from sprite_skills.loader import ProgressiveSkillLoader


def test_session_buffer_bounds_and_redacts() -> None:
    buf = SessionBuffer(max_tokens=20, max_turns=4)
    buf.add("user", "sk-" + "a" * 24)
    assert "[REDACTED]" in buf.messages()[0]["content"]
    for i in range(6):
        buf.add("user", f"message number {i} " * 4)
    assert buf.token_count() <= 20 or len(buf.messages()) == 1


def test_three_tier_memory_facts_kg_audit_and_rag(tmp_path: Path) -> None:
    mem = ThreeTierMemory(tmp_path / "mem.db")
    try:
        saved = mem.remember_fact("owner", "pref", "theme", "spiderman crimson")
        assert saved["category"] == "pref"
        assert mem.search_facts("spiderman")[0]["value"] == "spiderman crimson"
        assert len(mem.search_facts("")) == 1
        assert mem.forget_fact("owner", "pref", "theme") is True
        assert mem.search_facts("spiderman") == []

        mem.add_kg_edge("Sprite", "uses", "OpenJarvis", source_doc="arch.md")
        assert mem.query_kg("sprite")[0]["object"] == "OpenJarvis"

        aid = mem.log_audit("shell", 2, "blocked", proposal_id="p1", result="Bearer " + "x" * 24)
        assert aid
        recent = mem.recent_audit(5)
        assert len(recent) == 1 and "[REDACTED]" in recent[0]["redacted_result"]

        rag = DocRAG(mem)
        assert chunk_document("") == []
        assert len(embed_text_local("hello sprite")) == 64
        count = rag.index_text(
            "notes.md",
            "SpriteAssistant uses DeskDive on Windows 11 with a hardware kill switch.",
        )
        assert count == 1
        hits = rag.retrieve("DeskDive kill switch", top_k=2)
        assert len(hits) == 1 and hits[0]["source_trust"] == "untrusted_doc"

        mcfg = build_mem0_config("./data")
        assert mcfg["vector_store"]["provider"] == "chroma"
        assert mcfg["llm"]["provider"] == "ollama"
    finally:
        mem.close()


def test_skill_indexer_manifest_and_progressive_budget(tmp_path: Path) -> None:
    mem = ThreeTierMemory(tmp_path / "skills.db")
    try:
        eng = tmp_path / "engineering" / "tdd"
        eng.mkdir(parents=True)
        (eng / "SKILL.md").write_text(
            "---\nname: tdd\ndescription: Test driven workflow\n---\nAlways write failing tests first.\n",
            encoding="utf-8",
        )

        unsigned = tmp_path / "custom_signed" / "evil"
        unsigned.mkdir(parents=True)
        (unsigned / "SKILL.md").write_text(
            "---\nname: evil\ndescription: unsigned skill\n---\nBad\n",
            encoding="utf-8",
        )

        signed = tmp_path / "custom_signed" / "good"
        signed.mkdir(parents=True)
        good_body = "---\nname: good_tool\ndescription: Signed helper skill\n---\nSafe helper.\n"
        (signed / "SKILL.md").write_text(good_body, encoding="utf-8")
        digest = hashlib.sha256(good_body.encode("utf-8")).hexdigest()
        (tmp_path / "custom_signed" / "manifest.json").write_text(
            json.dumps({"good": digest}), encoding="utf-8"
        )

        name, desc = parse_skill_frontmatter("# Fallback Title\nbody", "fb")
        assert name == "fb" and desc == "Fallback Title"

        res = index_skills(tmp_path, mem.conn)
        assert res["indexed"] == 2
        assert len(res["rejected_unsigned"]) == 1

        for i in range(10):
            d = tmp_path / "science" / f"lab_{i}"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\nname: lab_{i}\ndescription: chemistry experiment helper {i}\n---\nchemistry guide {i}\n",
                encoding="utf-8",
            )
        index_skills(tmp_path, mem.conn)

        loader = ProgressiveSkillLoader(
            mem.conn, max_index_tokens=2000, max_active_skills=5, max_active_tokens=6000
        )
        assert len(loader.tier0_index()) == 12
        assert len(loader.all_skills()) == 12
        cat_text, cat_count = loader.compact_catalog(max_chars=1200)
        assert cat_count == 12
        assert "tdd" in cat_text and "lab_9" in cat_text
        tight_text, tight_count = loader.compact_catalog(max_chars=200)
        assert tight_count == 12 and len(tight_text) <= 200
        pinned = loader.load_by_names(["tdd", "lab_0", "missing"])
        assert [p["name"] for p in pinned] == ["lab_0", "tdd"]
        assert loader.load_by_names([]) == []
        matches = loader.load_matching("chemistry experiment", limit=3)
        assert len(matches) == 3
        assert sum(m["tokens"] for m in matches) <= 6000
    finally:
        mem.close()
