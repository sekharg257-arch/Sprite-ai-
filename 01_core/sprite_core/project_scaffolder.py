from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_PROJECTS_ROOT = Path(r"C:\SpriteProjects")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_MAX_SLUG_LEN = 48
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_LEADING_PROMPT_RE = re.compile(
    r"^(?:please\s+)?"
    r"(?:open\s+(?:vs\s*code|vscode)\s+(?:and\s+)?)?"
    r"(?:build|create|make|scaffold|generate|start|launch)\s+"
    r"(?:(?:a|an|the|me|new|simple|clean|modern|responsive)\s+)*"
    r"(?:(?:web\s*app|webapp|app|website|site|project|starter|api|service|store|shop)\s+)?"
    r"(?:(?:for|named|called|about)\s+)?",
    re.IGNORECASE,
)
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")
_FASTAPI_RE = re.compile(
    r"\b(?:fastapi|flask|python|backend|microservice|rest\s+api|api|server)\b",
    re.IGNORECASE,
)
_SHOP_RE = re.compile(
    r"\b(?:fruit\s*shop|fruitshop|storefront|store|shop|website|bakery|cafe|boutique|market|e-?commerce)\b",
    re.IGNORECASE,
)


def _error_result(
    error: str,
    *,
    project_dir: str = "",
    template: str = "",
) -> dict[str, Any]:
    return {
        "ok": False,
        "project_dir": project_dir,
        "template": template,
        "files": [],
        "opened_vscode": False,
        "error": error,
    }


def _slugify_goal(goal: str) -> str:
    cleaned = _LEADING_PROMPT_RE.sub("", goal.strip()).strip()
    candidate = cleaned or goal.strip()
    slug = _NON_SLUG_RE.sub("-", candidate.lower()).strip("-")
    if not slug:
        slug = _NON_SLUG_RE.sub("-", goal.lower()).strip("-")
    slug = slug[:_MAX_SLUG_LEN].strip("-")
    if slug in _WINDOWS_RESERVED_NAMES:
        slug = f"{slug}-app"
    return slug


def _display_title(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.split("-") if part) or "Sprite App"


def _select_template(goal: str) -> str:
    if _FASTAPI_RE.search(goal):
        return "python_fastapi"
    if _SHOP_RE.search(goal):
        return "html_shop"
    return "generic_web"


def _render_html_shop(title: str, slug: str) -> dict[str, str]:
    safe_title = html.escape(title)
    index_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <header class="site-header">
    <div>
      <p class="eyebrow">Fresh Local Storefront</p>
      <h1>{safe_title}</h1>
    </div>
    <button id="cart-button" class="cart-pill" type="button" aria-live="polite">
      Cart: <span id="cart-count">0</span>
    </button>
  </header>

  <main class="container">
    <section class="hero">
      <h2>Curated picks ready to order</h2>
      <p>Filter by category and add items to your basket.</p>
      <div id="filter-bar" class="filter-bar" role="group" aria-label="Product categories"></div>
    </section>

    <section id="product-grid" class="product-grid" aria-label="Products"></section>

    <aside class="basket-panel" aria-label="Basket summary">
      <h2>Basket Summary</h2>
      <ul id="basket-list" class="basket-list"></ul>
      <div class="basket-footer">
        <strong>Total: $<span id="basket-total">0.00</span></strong>
        <button id="clear-cart" type="button">Clear Basket</button>
      </div>
    </aside>
  </main>

  <script src="app.js"></script>
</body>
</html>
"""
    styles_css = """:root {
  color-scheme: light;
  --bg: #f7f4ee;
  --surface: #ffffff;
  --ink: #1f2421;
  --muted: #5a635d;
  --accent: #2a7b4c;
  --accent-dark: #1d5936;
  --border: #dfd8ca;
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--ink);
  line-height: 1.5;
}

.site-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 1.25rem 2rem;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  gap: 1rem;
  flex-wrap: wrap;
}

.eyebrow {
  margin: 0;
  font-size: 0.78rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--accent);
  font-weight: 700;
}

h1 {
  margin: 0.1rem 0 0;
  font-size: 1.75rem;
}

.cart-pill,
button {
  border: 1px solid var(--accent);
  background: var(--accent);
  color: #fff;
  padding: 0.55rem 1rem;
  border-radius: 999px;
  cursor: pointer;
  font-weight: 600;
}

button:hover {
  background: var(--accent-dark);
}

.container {
  max-width: 1080px;
  margin: 0 auto;
  padding: 2rem 1.5rem 3rem;
  display: grid;
  gap: 1.5rem;
}

.hero {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 1.5rem;
}

.filter-bar {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  margin-top: 1rem;
}

.filter-btn {
  background: transparent;
  color: var(--ink);
  border-color: var(--border);
}

.filter-btn.active {
  background: var(--ink);
  color: #fff;
  border-color: var(--ink);
}

.product-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 1rem;
}

.card,
.basket-panel {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 1.25rem;
}

.card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.75rem;
}

.tag {
  display: inline-block;
  font-size: 0.75rem;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.06em;
}

.price {
  font-size: 1.15rem;
  font-weight: 700;
  margin: 0;
}

.basket-list {
  list-style: none;
  padding: 0;
  margin: 0.75rem 0 1rem;
  display: grid;
  gap: 0.45rem;
}

.basket-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  flex-wrap: wrap;
}
"""
    app_js = """const PRODUCTS = [
  { id: "seasonal-box", name: "Seasonal Crate", category: "Bundles", price: 18.0 },
  { id: "citrus-pack", name: "Citrus Trio", category: "Citrus", price: 7.5 },
  { id: "berry-basket", name: "Berry Basket", category: "Berries", price: 6.25 },
  { id: "orchard-apples", name: "Orchard Apples", category: "Orchard", price: 5.5 },
  { id: "tropical-mix", name: "Tropical Sampler", category: "Tropical", price: 12.0 },
  { id: "herb-bundle", name: "Fresh Mint & Herbs", category: "Bundles", price: 4.0 },
];

const state = {
  category: "All",
  cart: new Map(),
};

function renderFilters() {
  const bar = document.getElementById("filter-bar");
  bar.textContent = "";
  const categories = ["All", ...new Set(PRODUCTS.map((p) => p.category))];
  for (const cat of categories) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = cat === state.category ? "filter-btn active" : "filter-btn";
    btn.textContent = cat;
    btn.addEventListener("click", () => {
      state.category = cat;
      renderFilters();
      renderProducts();
    });
    bar.appendChild(btn);
  }
}

function renderProducts() {
  const grid = document.getElementById("product-grid");
  grid.textContent = "";
  const visible =
    state.category === "All"
      ? PRODUCTS
      : PRODUCTS.filter((item) => item.category === state.category);

  for (const item of visible) {
    const card = document.createElement("article");
    card.className = "card";

    const top = document.createElement("div");
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = item.category;
    const heading = document.createElement("h3");
    heading.textContent = item.name;
    top.append(tag, heading);

    const price = document.createElement("p");
    price.className = "price";
    price.textContent = `$${item.price.toFixed(2)}`;

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.textContent = "Add to Cart";
    addBtn.addEventListener("click", () => {
      state.cart.set(item.id, (state.cart.get(item.id) || 0) + 1);
      renderBasket();
    });

    card.append(top, price, addBtn);
    grid.appendChild(card);
  }
}

function renderBasket() {
  const list = document.getElementById("basket-list");
  list.textContent = "";
  let total = 0;
  let count = 0;

  for (const [id, qty] of state.cart.entries()) {
    const item = PRODUCTS.find((p) => p.id === id);
    if (!item) continue;
    const lineTotal = item.price * qty;
    total += lineTotal;
    count += qty;

    const li = document.createElement("li");
    li.textContent = `${item.name} x${qty} — $${lineTotal.toFixed(2)}`;
    list.appendChild(li);
  }

  if (count === 0) {
    const empty = document.createElement("li");
    empty.textContent = "Your basket is empty.";
    list.appendChild(empty);
  }

  document.getElementById("cart-count").textContent = String(count);
  document.getElementById("basket-total").textContent = total.toFixed(2);
}

document.getElementById("clear-cart").addEventListener("click", () => {
  state.cart.clear();
  renderBasket();
});

document.getElementById("cart-button").addEventListener("click", () => {
  document.querySelector(".basket-panel").scrollIntoView({ behavior: "smooth" });
});

renderFilters();
renderProducts();
renderBasket();
"""
    readme_md = f"""# {title}

Responsive static storefront scaffolded by SpriteAssistant (`{slug}`).

## Run Locally

Open `index.html` directly in your browser, or serve locally:

```powershell
python -m http.server 8080
```
"""
    return {
        "index.html": index_html,
        "styles.css": styles_css,
        "app.js": app_js,
        "README.md": readme_md,
    }


def _render_python_fastapi(title: str, slug: str) -> dict[str, str]:
    title_literal = json.dumps(title)
    main_py = f"""from __future__ import annotations

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title={title_literal})

_ITEMS: list[dict[str, object]] = []


class ItemIn(BaseModel):
    name: str
    price: float = 0.0


@app.get("/health")
def health() -> dict[str, object]:
    return {{"ok": True, "service": {title_literal}}}


@app.get("/items")
def list_items() -> dict[str, object]:
    return {{"items": _ITEMS}}


@app.post("/items", status_code=201)
def create_item(item: ItemIn) -> dict[str, object]:
    record = {{"id": len(_ITEMS) + 1, "name": item.name, "price": item.price}}
    _ITEMS.append(record)
    return record
"""
    requirements_txt = """fastapi>=0.115
uvicorn[standard]>=0.32
pytest>=8.3
httpx>=0.27
"""
    test_main_py = """from fastapi.testclient import TestClient

from main import app


def test_health_and_items() -> None:
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    created = client.post("/items", json={"name": "Sample", "price": 9.5})
    assert created.status_code == 201
    assert created.json()["id"] == 1
"""
    readme_md = f"""# {title}

Minimal FastAPI starter scaffolded by SpriteAssistant (`{slug}`).

## Run Locally

```powershell
pip install -r requirements.txt
uvicorn main:app --reload --host 127.0.0.1 --port 8001
```
"""
    return {
        "main.py": main_py,
        "requirements.txt": requirements_txt,
        "test_main.py": test_main_py,
        "README.md": readme_md,
    }


def _render_generic_web(title: str, slug: str) -> dict[str, str]:
    safe_title = html.escape(title)
    index_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <main class="shell">
    <p class="badge">SpriteAssistant Starter</p>
    <h1>{safe_title}</h1>
    <p class="lead">A clean, dependency-free HTML/CSS/JS workspace ready to customize.</p>

    <section class="panel">
      <h2>Quick Notes</h2>
      <form id="note-form" class="note-form">
        <input id="note-input" type="text" placeholder="Add a task or idea..." required>
        <button type="submit">Add</button>
      </form>
      <ul id="note-list" class="note-list"></ul>
    </section>
  </main>
  <script src="app.js"></script>
</body>
</html>
"""
    styles_css = """:root {
  color-scheme: dark;
  --bg: #0f1419;
  --panel: #19212a;
  --ink: #ecf2f8;
  --muted: #93a1b1;
  --accent: #38bdf8;
  --border: #2a3644;
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 2rem 1rem;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--ink);
}

.shell {
  width: min(680px, 100%);
  display: grid;
  gap: 1rem;
}

.badge {
  margin: 0;
  color: var(--accent);
  font-size: 0.8rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

h1 {
  margin: 0;
  font-size: 2rem;
}

.lead {
  margin: 0;
  color: var(--muted);
}

.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 1.25rem;
}

.note-form {
  display: flex;
  gap: 0.5rem;
}

input {
  flex: 1;
  padding: 0.6rem 0.8rem;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--ink);
}

button {
  padding: 0.6rem 1rem;
  border-radius: 8px;
  border: 0;
  background: var(--accent);
  color: #082032;
  font-weight: 700;
  cursor: pointer;
}

.note-list {
  margin: 1rem 0 0;
  padding-left: 1.2rem;
  display: grid;
  gap: 0.4rem;
}
"""
    app_js = """const form = document.getElementById("note-form");
const input = document.getElementById("note-input");
const list = document.getElementById("note-list");

const INITIAL_NOTES = ["Review layout in index.html", "Customize palette in styles.css"];

function addNote(text) {
  const item = document.createElement("li");
  item.textContent = text;
  list.appendChild(item);
}

for (const note of INITIAL_NOTES) {
  addNote(note);
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = input.value.trim();
  if (!value) return;
  addNote(value);
  input.value = "";
});
"""
    readme_md = f"""# {title}

Clean HTML/CSS/JS starter scaffolded by SpriteAssistant (`{slug}`).

## Run Locally

Open `index.html` directly in your browser, or serve locally:

```powershell
python -m http.server 8080
```
"""
    return {
        "index.html": index_html,
        "styles.css": styles_css,
        "app.js": app_js,
        "README.md": readme_md,
    }


def _render_template(template: str, title: str, slug: str) -> dict[str, str]:
    if template == "html_shop":
        return _render_html_shop(title, slug)
    if template == "python_fastapi":
        return _render_python_fastapi(title, slug)
    return _render_generic_web(title, slug)


def _launch_vscode(project_dir: Path) -> tuple[bool, str | None]:
    code_bin = shutil.which("code") or shutil.which("code.cmd")
    if not code_bin:
        return False, None
    try:
        subprocess.Popen(  # noqa: S603
            [code_bin, str(project_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as exc:
        return False, f"vscode_launch_failed:{exc.__class__.__name__}"
    return True, None


def scaffold_and_open_app(
    goal: str,
    *,
    base_root: Path | None = None,
    launch_vscode: bool = True,
) -> dict[str, Any]:
    """Safely scaffold a starter project inside `base_root` and optionally open VS Code."""
    raw_goal = (goal or "").strip()
    if not raw_goal:
        return _error_result("empty_goal")
    if ".." in raw_goal or "/" in raw_goal or "\\" in raw_goal:
        return _error_result("invalid_project_name")

    slug = _slugify_goal(raw_goal)
    if not slug or slug in {".", ".."}:
        return _error_result("empty_slug")

    resolved_base = (base_root or DEFAULT_PROJECTS_ROOT).expanduser().resolve()
    project_dir = (resolved_base / slug).resolve()
    if not project_dir.is_relative_to(resolved_base) or project_dir == resolved_base:
        return _error_result("path_outside_base_root")

    template = _select_template(raw_goal)
    if project_dir.exists():
        if not project_dir.is_dir():
            return _error_result(
                "target_not_a_directory",
                project_dir=str(project_dir),
                template=template,
            )
        if any(project_dir.iterdir()):
            return _error_result(
                "directory_not_empty",
                project_dir=str(project_dir),
                template=template,
            )

    try:
        project_dir.mkdir(parents=True, exist_ok=True)
        files_map = _render_template(template, _display_title(slug), slug)
        created_files: list[str] = []
        for rel_name, content in files_map.items():
            dest = (project_dir / rel_name).resolve()
            if not dest.is_relative_to(project_dir):
                return _error_result(
                    "template_path_escape",
                    project_dir=str(project_dir),
                    template=template,
                )
            dest.write_text(content, encoding="utf-8")
            if not dest.is_file():
                return _error_result(
                    f"file_verification_failed:{rel_name}",
                    project_dir=str(project_dir),
                    template=template,
                )
            created_files.append(rel_name)
    except OSError as exc:
        return _error_result(
            f"scaffold_io_error:{exc.__class__.__name__}",
            project_dir=str(project_dir),
            template=template,
        )

    opened_vscode = False
    error: str | None = None
    if launch_vscode:
        opened_vscode, error = _launch_vscode(project_dir)

    return {
        "ok": True,
        "project_dir": str(project_dir),
        "template": template,
        "files": created_files,
        "opened_vscode": opened_vscode,
        "error": error,
    }
