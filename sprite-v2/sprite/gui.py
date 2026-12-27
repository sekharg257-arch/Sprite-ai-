from __future__ import annotations

import json
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from . import __version__
from . import memory as memory_mod
from .backend import Backend
from .client import UltronClient, UltronError
from .config import SpriteConfig
from .security import redact


class SpriteGUI:
    def __init__(self, root: tk.Tk, cfg: SpriteConfig, repo=None):
        self.root = root
        self.cfg = cfg
        self.client = UltronClient(cfg.base_url, cfg.timeout)
        self.backend = Backend(cfg, repo)
        self.history: list[dict[str, str]] = []
        self.busy = False

        self.root.title(f"SPRITE v2 — Spider Protocol {__version__}")
        self.root.geometry("1020x720")
        self.root.minsize(780, 540)

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True)

        self.chat_frame = ttk.Frame(self.notebook, padding=8)
        self.desktop_frame = ttk.Frame(self.notebook, padding=8)
        self.memory_frame = ttk.Frame(self.notebook, padding=8)
        self.system_frame = ttk.Frame(self.notebook, padding=8)

        self.notebook.add(self.chat_frame, text="Chat")
        self.notebook.add(self.desktop_frame, text="Desktop")
        self.notebook.add(self.memory_frame, text="Memory")
        self.notebook.add(self.system_frame, text="System")

        self._build_chat()
        self._build_desktop()
        self._build_memory()
        self._build_system()
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    # -- chat ------------------------------------------------------------
    def _build_chat(self) -> None:
        self.transcript = tk.Text(self.chat_frame, wrap="word", state="disabled", height=20)
        self.transcript.pack(fill="both", expand=True)
        for tag, color in (("you", "#1f6feb"), ("sprite", "#238636"),
                           ("error", "#cf222e"), ("system", "#8b949e")):
            self.transcript.tag_configure(tag, foreground=color)

        bar = ttk.Frame(self.chat_frame)
        bar.pack(fill="x", pady=(8, 0))
        self.entry = ttk.Entry(bar)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self.send)
        self.send_btn = ttk.Button(bar, text="Send", command=self.send)
        self.send_btn.pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Voice", command=self.launch_voice).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Clear", command=self.clear_chat).pack(side="left", padx=(6, 0))

    def append(self, role: str, text: str) -> None:
        self.transcript.config(state="normal")
        self.transcript.insert("end", f"{role}: ", role)
        self.transcript.insert("end", f"{text}\n\n")
        self.transcript.see("end")
        self.transcript.config(state="disabled")

    def clear_chat(self) -> None:
        self.history.clear()
        self.transcript.config(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.config(state="disabled")

    def send(self, _event=None) -> None:
        text = self.entry.get().strip()
        if not text or self.busy:
            return
        self.entry.delete(0, "end")
        self.append("you", text)

        clean, findings = redact(text, self.cfg.redact)
        if findings:
            self.append("system", "redacted: " + ", ".join(sorted(set(findings))))
        self.history.append({"role": "user", "content": clean})

        self.busy = True
        self.send_btn.config(state="disabled")
        threading.Thread(target=self._chat_worker, daemon=True).start()

    def _chat_worker(self) -> None:
        try:
            out = self.client.chat(self.history, model=self.cfg.model or None)
            assert isinstance(out, str)
            out, _ = redact(out, self.cfg.redact)
            self.history.append({"role": "assistant", "content": out})
            self.root.after(0, lambda t=out: self.append("sprite", t))
        except UltronError as exc:
            self.root.after(0, lambda e=str(exc): self.append("error", e))
        finally:
            self.root.after(0, self._chat_done)

    def _chat_done(self) -> None:
        self.busy = False
        self.send_btn.config(state="normal")

    def launch_voice(self) -> None:
        def worker() -> None:
            try:
                self.backend.ensure_running(wait=True)
                self.backend.start_desktop()
                self.root.after(0, lambda: self.append("system", "Voice layer launched."))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self.append("error", e))

        threading.Thread(target=worker, daemon=True).start()

    # -- desktop ---------------------------------------------------------
    def _build_desktop(self) -> None:
        bar = ttk.Frame(self.desktop_frame)
        bar.pack(fill="x")
        self.desktop_entry = ttk.Entry(bar)
        self.desktop_entry.pack(side="left", fill="x", expand=True)
        self.desktop_entry.bind("<Return>", lambda _e: self._run_desktop())
        ttk.Button(bar, text="Run", command=self._run_desktop).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="List windows", command=self._list_windows).pack(side="left", padx=(6, 0))

        self.desktop_out = tk.Text(self.desktop_frame, wrap="word", height=20, state="disabled")
        self.desktop_out.pack(fill="both", expand=True, pady=(8, 0))

    def _desktop_append(self, text: str) -> None:
        self.desktop_out.config(state="normal")
        self.desktop_out.insert("end", text.rstrip() + "\n")
        self.desktop_out.see("end")
        self.desktop_out.config(state="disabled")

    def _run_desktop(self) -> None:
        task = self.desktop_entry.get().strip()
        if not task:
            return
        self.desktop_entry.delete(0, "end")
        self._desktop_append(f"> {task}")

        def worker() -> None:
            try:
                from sprite.desktop.planner import plan_from_text
                from sprite.desktop.executor import execute
                actions = plan_from_text(task, self.client)
                if not actions:
                    self.root.after(0, lambda: self._desktop_append("no actions planned"))
                    return
                for action in actions:
                    self.root.after(0, lambda a=action: self._desktop_append(
                        f"→ {a.kind} {a.params}"))
                    result = execute(action)
                    self.root.after(0, lambda r=result: self._desktop_append(
                        f"  {'OK' if r.ok else 'FAIL'}: {r.detail}"))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._desktop_append(f"error: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _list_windows(self) -> None:
        try:
            from sprite.desktop.windows_uia import list_windows
            wins = list_windows()
            if not wins:
                self._desktop_append("(no windows — pywinauto unavailable?)")
                return
            for w in wins:
                self._desktop_append(f"{w['title']}  [{w['class_name']}]  {w['rect']}")
        except Exception as exc:
            self._desktop_append(f"error: {exc}")

    # -- memory ----------------------------------------------------------
    def _build_memory(self) -> None:
        top = ttk.Frame(self.memory_frame)
        top.pack(fill="x")
        self.mem_path = ttk.Entry(top)
        self.mem_path.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Browse", command=self._browse_memory).pack(side="left", padx=(6, 0))
        ttk.Button(top, text="Index", command=self._index_memory).pack(side="left", padx=(6, 0))

        mid = ttk.Frame(self.memory_frame)
        mid.pack(fill="x", pady=(8, 0))
        self.mem_query = ttk.Entry(mid)
        self.mem_query.pack(side="left", fill="x", expand=True)
        self.mem_query.bind("<Return>", lambda _e: self._search_memory())
        ttk.Button(mid, text="Search", command=self._search_memory).pack(side="left", padx=(6, 0))

        self.mem_out = tk.Text(self.memory_frame, wrap="word", height=18, state="disabled")
        self.mem_out.pack(fill="both", expand=True, pady=(8, 0))

    def _browse_memory(self) -> None:
        path = filedialog.askopenfilename(title="Choose a document to index")
        if path:
            self.mem_path.delete(0, "end")
            self.mem_path.insert(0, path)

    def _index_memory(self) -> None:
        path = self.mem_path.get().strip()
        if not path:
            return
        self._mem_append(f"indexing {path} ...\n")

        def worker() -> None:
            try:
                cp = memory_mod.index_path(self.cfg, self.backend.repo, path)
                text = (cp.stdout or "") + (cp.stderr or "")
            except Exception as exc:
                text = f"error: {exc}"
            self.root.after(0, lambda t=text: self._mem_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def _search_memory(self) -> None:
        query = self.mem_query.get().strip()
        if not query:
            return

        def worker() -> None:
            try:
                cp = memory_mod.search(self.cfg, self.backend.repo, query)
                text = (cp.stdout or "") + (cp.stderr or "")
            except Exception as exc:
                text = f"error: {exc}"
            self.root.after(0, lambda t=text: self._mem_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def _mem_append(self, text: str) -> None:
        self.mem_out.config(state="normal")
        self.mem_out.insert("end", text.rstrip() + "\n")
        self.mem_out.see("end")
        self.mem_out.config(state="disabled")

    # -- system ----------------------------------------------------------
    def _build_system(self) -> None:
        bar = ttk.Frame(self.system_frame)
        bar.pack(fill="x")
        ttk.Button(bar, text="Start backend", command=self.start_backend).pack(side="left")
        ttk.Button(bar, text="Stop backend", command=self.stop_backend).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Check health", command=self.check_health).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Open HUD", command=self.open_hud).pack(side="left", padx=(6, 0))

        self.sys_out = tk.Text(self.system_frame, wrap="word", height=20, state="disabled")
        self.sys_out.pack(fill="both", expand=True, pady=(8, 0))
        self._sys_append(
            f"base_url: {self.cfg.base_url}\n"
            f"repo: {self.backend.repo or '(auto-detect)'}\n"
            f"log: {self.backend.log_path}\n"
        )

    def _sys_append(self, text: str) -> None:
        self.sys_out.config(state="normal")
        self.sys_out.insert("end", text.rstrip() + "\n")
        self.sys_out.see("end")
        self.sys_out.config(state="disabled")

    def start_backend(self) -> None:
        def worker() -> None:
            try:
                self.backend.ensure_running(wait=True)
                self.root.after(0, lambda: self._sys_append("backend healthy"))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._sys_append(f"error: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def stop_backend(self) -> None:
        stopped = self.backend.stop()
        self._sys_append("stopped" if stopped else "no backend PID found")

    def check_health(self) -> None:
        def worker() -> None:
            try:
                health = self.client.health()
                text = json.dumps(health, indent=2)
            except UltronError as exc:
                text = f"down: {exc}"
            self.root.after(0, lambda t=text: self._sys_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def open_hud(self) -> None:
        import webbrowser
        webbrowser.open("http://localhost:5173/ultron")


def run_gui(cfg: SpriteConfig, repo=None) -> None:
    root = tk.Tk()
    SpriteGUI(root, cfg, repo)
    root.mainloop()
