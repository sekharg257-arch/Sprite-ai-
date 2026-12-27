from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
p = str(ROOT / "01_core")
if p not in sys.path:
    sys.path.insert(0, p)

from sprite_core.project_scaffolder import scaffold_and_open_app  # noqa: E402


def test_scaffold_html_shop_template(tmp_path: Path) -> None:
    res = scaffold_and_open_app("build app for fresh fruit shop", base_root=tmp_path, launch_vscode=False)
    assert res["ok"] is True
    assert res["template"] == "html_shop"
    assert res["opened_vscode"] is False
    assert res["error"] in ("", None)
    proj = Path(res["project_dir"])
    assert proj.resolve().is_relative_to(tmp_path.resolve())
    assert res["files"]
    for rel in res["files"]:
        fp = Path(rel) if Path(rel).is_absolute() else proj / rel
        assert fp.is_file()


def test_scaffold_python_fastapi_template(tmp_path: Path) -> None:
    res = scaffold_and_open_app("create a python fastapi api service", base_root=tmp_path, launch_vscode=False)
    assert res["ok"] is True
    assert res["template"] == "python_fastapi"
    assert res["opened_vscode"] is False
    proj = Path(res["project_dir"])
    assert proj.resolve().is_relative_to(tmp_path.resolve())
    assert len(res["files"]) >= 1
    assert any("py" in str(f).lower() for f in res["files"])


def test_scaffold_generic_web_template_and_vscode_launch(tmp_path: Path) -> None:
    popen_mock = MagicMock()
    with (
        patch("sprite_core.project_scaffolder.shutil.which", return_value="C:/VSCode/code.cmd"),
        patch("sprite_core.project_scaffolder.subprocess.Popen", popen_mock),
    ):
        res = scaffold_and_open_app("build a study timer dashboard", base_root=tmp_path, launch_vscode=True)
    assert res["ok"] is True
    assert res["template"] == "generic_web"
    assert res["opened_vscode"] is True
    popen_mock.assert_called_once()
    call_args, call_kwargs = popen_mock.call_args
    assert isinstance(call_args[0], list)
    assert call_kwargs.get("shell", False) is False

    # Missing code binary still returns ok=True with opened_vscode=False
    with patch("sprite_core.project_scaffolder.shutil.which", return_value=None):
        res_no_code = scaffold_and_open_app("build a notes board", base_root=tmp_path, launch_vscode=True)
    assert res_no_code["ok"] is True
    assert res_no_code["opened_vscode"] is False


def test_scaffold_blocks_traversal_and_non_empty_overwrite(tmp_path: Path) -> None:
    trav = scaffold_and_open_app("build app for ../../evil_escape", base_root=tmp_path, launch_vscode=False)
    if trav["ok"]:
        assert Path(trav["project_dir"]).resolve().is_relative_to(tmp_path.resolve())
    else:
        assert trav["error"]

    # Empty/punctuation-only goal rejected cleanly
    empty = scaffold_and_open_app("   ...///   ", base_root=tmp_path, launch_vscode=False)
    assert empty["ok"] is False and empty["error"]

    # Non-empty existing directory is never overwritten
    first = scaffold_and_open_app("build app for mango store", base_root=tmp_path, launch_vscode=False)
    assert first["ok"] is True
    sentinel = Path(first["project_dir"]) / "keep_me.txt"
    sentinel.write_text("do not delete", encoding="utf-8")

    second = scaffold_and_open_app("build app for mango store", base_root=tmp_path, launch_vscode=False)
    assert second["ok"] is False
    assert sentinel.read_text(encoding="utf-8") == "do not delete"
