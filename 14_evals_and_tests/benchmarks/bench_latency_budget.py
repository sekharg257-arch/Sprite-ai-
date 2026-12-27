from __future__ import annotations

import json
import time

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.policy import redact_secrets


def main() -> None:
    t0 = time.perf_counter()
    rt = bootstrap_runtime()
    boot_ms = round((time.perf_counter() - t0) * 1000, 2)

    t1 = time.perf_counter()
    catalog, skill_count = rt.skill_loader.compact_catalog(2400)
    catalog_ms = round((time.perf_counter() - t1) * 1000, 2)

    t2 = time.perf_counter()
    summary = rt.engines.summary_counts()
    engines_ms = round((time.perf_counter() - t2) * 1000, 2)

    t3 = time.perf_counter()
    sample = "prefix sk-abcdefghijklmnopqrstuvwxyz1234 suffix"
    redacted = redact_secrets(sample)
    redact_ms = round((time.perf_counter() - t3) * 1000, 4)

    rt.memory.close()
    print(
        json.dumps(
            {
                "boot_ms": boot_ms,
                "catalog_ms": catalog_ms,
                "catalog_chars": len(catalog),
                "catalog_skills": skill_count,
                "engines_probe_ms": engines_ms,
                "engines_summary": summary,
                "redact_ms": redact_ms,
                "secret_scrubbed": "[REDACTED]" in redacted,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
