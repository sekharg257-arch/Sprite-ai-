from __future__ import annotations

import uvicorn

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.server import create_app


def main() -> None:
    """Single master launcher unifying SpriteCore, 66 repos, memory, voice, vision, and HUD."""
    rt = bootstrap_runtime()
    engines = rt.engines.summary_counts()
    print(
        f"S.P.R.I.T.E. Master Brain online on http://{rt.settings.bind_host}:{rt.settings.server_port} "
        f"| model={rt.brain.active_model} | repos={len(rt.repo_updater.list_ingested())} "
        f"| skills={rt.skill_loader.total_count()} | live_engines={engines['live_ready']}/{engines['total']}"
    )
    app = create_app(rt.settings, runtime=rt)
    uvicorn.run(app, host=rt.settings.bind_host, port=rt.settings.server_port)


if __name__ == "__main__":
    main()
