"""Tier 2 COM automation pinned to a single dedicated STA thread (prevents RPC_E_WRONG_THREAD)."""

from __future__ import annotations

import ctypes
import importlib
import queue
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from common.schemas import SideEffectClass, ToolContract
from execution.mcp_mesh import ExecutionError, TierUnavailableError, ToolDefinition

COINIT_APARTMENTTHREADED = 0x2
T = TypeVar("T")


class _StaWorkItem:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


def _default_coinit() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.oledll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    except OSError:
        return


def _default_couninit() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.oledll.ole32.CoUninitialize()
    except OSError:
        return


class StaThreadExecutor:
    """Executes all COM operations on ONE dedicated STA-initialized worker thread."""

    def __init__(
        self,
        *,
        max_queue_size: int = 64,
        coinit: Callable[[], None] = _default_coinit,
        couninit: Callable[[], None] = _default_couninit,
    ) -> None:
        self._queue: queue.Queue[_StaWorkItem | None] = queue.Queue(maxsize=max_queue_size)
        self._coinit = coinit
        self._couninit = couninit
        self._ready = threading.Event()
        self._closed = False
        self._thread_id: int | None = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, name="winai-com-sta", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise ExecutionError("STA executor thread failed to initialize")

    @property
    def thread_id(self) -> int:
        """OS/Python thread identifier of the dedicated STA thread."""
        if self._thread_id is None:
            raise ExecutionError("STA executor thread not started")
        return self._thread_id

    def _loop(self) -> None:
        self._thread_id = threading.get_ident()
        self._coinit()
        self._ready.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                try:
                    item.value = item.fn()
                except BaseException as exc:
                    item.error = exc
                finally:
                    item.done.set()
        finally:
            self._couninit()

    def run(self, fn: Callable[[], T], *, timeout_seconds: float = 30.0) -> T:
        """Submit fn to execute exclusively on the dedicated STA thread."""
        with self._lock:
            if self._closed:
                raise ExecutionError("STA executor is closed")
            item = _StaWorkItem(fn)
            try:
                self._queue.put(item, timeout=timeout_seconds)
            except queue.Full as exc:
                raise TierUnavailableError("STA execution queue full") from exc
        if not item.done.wait(timeout=timeout_seconds):
            raise TierUnavailableError("STA execution timed out")
        if item.error is not None:
            raise item.error
        return item.value  # type: ignore[no-any-return]

    def close(self) -> None:
        """Gracefully stop the dedicated STA thread and run CoUninitialize."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._queue.put(None)
        self._thread.join(timeout=5.0)

    def __enter__(self) -> StaThreadExecutor:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class ComBackend(ABC):
    """Abstract Tier 2 COM automation backend (Excel, Word, Outlook draft, Explorer)."""

    @abstractmethod
    def excel_workbook_summary(self, path: str) -> dict[str, Any]:
        """Read workbook metadata and sheet summary without modifying the workbook."""

    @abstractmethod
    def word_create_document(
        self,
        path: str,
        title: str,
        paragraphs: Sequence[str],
    ) -> dict[str, Any]:
        """Create a Word document locally."""

    @abstractmethod
    def outlook_create_draft(
        self,
        to: Sequence[str],
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        """Create an Outlook draft item (NEVER auto-sends)."""

    @abstractmethod
    def explorer_select_item(self, path: str) -> dict[str, Any]:
        """Highlight a file or folder in Windows Explorer."""


@dataclass
class _MockComState:
    thread_ids: list[int]
    excel_calls: list[str]
    word_docs: list[dict[str, Any]]
    outlook_drafts: list[dict[str, Any]]
    explorer_selections: list[str]


class MockComBackend(ComBackend):
    """Deterministic COM backend enforcing STA thread-ID affinity and draft-only Outlook."""

    def __init__(self, expected_thread_id: int | None = None) -> None:
        self.expected_thread_id = expected_thread_id
        self.state = _MockComState(
            thread_ids=[],
            excel_calls=[],
            word_docs=[],
            outlook_drafts=[],
            explorer_selections=[],
        )

    def _record_thread(self) -> int:
        tid = threading.get_ident()
        if self.expected_thread_id is not None and tid != self.expected_thread_id:
            raise ExecutionError(
                f"RPC_E_WRONG_THREAD: expected {self.expected_thread_id}, got {tid}"
            )
        self.state.thread_ids.append(tid)
        return tid

    def excel_workbook_summary(self, path: str) -> dict[str, Any]:
        tid = self._record_thread()
        self.state.excel_calls.append(path)
        return {"path": path, "sheets": ["Summary", "Data"], "row_count": 42, "thread_id": tid}

    def word_create_document(
        self,
        path: str,
        title: str,
        paragraphs: Sequence[str],
    ) -> dict[str, Any]:
        tid = self._record_thread()
        doc = {
            "path": path,
            "title": title,
            "paragraphs": list(paragraphs),
            "thread_id": tid,
        }
        self.state.word_docs.append(doc)
        return doc

    def outlook_create_draft(
        self,
        to: Sequence[str],
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        tid = self._record_thread()
        draft = {
            "to": list(to),
            "subject": subject,
            "body": body,
            "sent": False,
            "folder": "Drafts",
            "thread_id": tid,
        }
        self.state.outlook_drafts.append(draft)
        return draft

    def explorer_select_item(self, path: str) -> dict[str, Any]:
        tid = self._record_thread()
        self.state.explorer_selections.append(path)
        return {"selected": path, "thread_id": tid}


class WindowsComBackend(ComBackend):
    """Windows COM backend lazily importing pywin32 (Outlook strictly draft-only)."""

    def _require_win32com(self) -> Any:
        try:
            return importlib.import_module("win32com.client")
        except ImportError as exc:
            raise TierUnavailableError("pywin32 not installed for Tier 2 COM") from exc

    def excel_workbook_summary(self, path: str) -> dict[str, Any]:
        client = self._require_win32com()
        excel = client.DispatchEx("Excel.Application")
        excel.Visible = False
        try:
            wb = excel.Workbooks.Open(path, ReadOnly=True)
            try:
                sheets = [str(sheet.Name) for sheet in wb.Sheets]
                return {"path": path, "sheets": sheets, "thread_id": threading.get_ident()}
            finally:
                wb.Close(SaveChanges=False)
        finally:
            excel.Quit()

    def word_create_document(
        self,
        path: str,
        title: str,
        paragraphs: Sequence[str],
    ) -> dict[str, Any]:
        client = self._require_win32com()
        word = client.DispatchEx("Word.Application")
        word.Visible = False
        try:
            doc = word.Documents.Add()
            doc.Content.Text = "\n".join([title, *paragraphs])
            doc.SaveAs2(path)
            doc.Close(SaveChanges=False)
            return {"path": path, "title": title, "thread_id": threading.get_ident()}
        finally:
            word.Quit()

    def outlook_create_draft(
        self,
        to: Sequence[str],
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        client = self._require_win32com()
        outlook = client.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)
        mail.To = "; ".join(to)
        mail.Subject = subject
        mail.Body = body
        mail.Save()
        return {
            "to": list(to),
            "subject": subject,
            "sent": False,
            "folder": "Drafts",
            "thread_id": threading.get_ident(),
        }

    def explorer_select_item(self, path: str) -> dict[str, Any]:
        client = self._require_win32com()
        shell = client.Dispatch("Shell.Application")
        shell.Explore(path)
        return {"selected": path, "thread_id": threading.get_ident()}


class ComStaService:
    """High-level Tier 2 facade routing every COM invocation through one STA thread."""

    def __init__(
        self,
        backend: ComBackend,
        executor: StaThreadExecutor | None = None,
    ) -> None:
        self._backend = backend
        self._owns_executor = executor is None
        self._executor = executor if executor is not None else StaThreadExecutor()

    @property
    def sta_thread_id(self) -> int:
        """Thread ID of the dedicated STA thread owning all COM calls."""
        return self._executor.thread_id

    def excel_summary(self, path: str) -> dict[str, Any]:
        """Summarize an Excel workbook on the STA thread."""
        return self._executor.run(lambda: self._backend.excel_workbook_summary(path))

    def create_word_doc(
        self,
        path: str,
        title: str,
        paragraphs: Sequence[str],
    ) -> dict[str, Any]:
        """Create a Word document on the STA thread."""
        return self._executor.run(
            lambda: self._backend.word_create_document(path, title, paragraphs)
        )

    def queue_outlook_draft(
        self,
        to: Sequence[str],
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        """Create a draft Outlook item on the STA thread (never auto-sends)."""
        return self._executor.run(lambda: self._backend.outlook_create_draft(to, subject, body))

    def select_in_explorer(self, path: str) -> dict[str, Any]:
        """Select a file/directory in Explorer on the STA thread."""
        return self._executor.run(lambda: self._backend.explorer_select_item(path))

    def _office_tools(self) -> tuple[ToolDefinition, ...]:
        excel = ToolDefinition(
            contract=ToolContract(
                name="tier2.excel_summary", side_effect_class=SideEffectClass.READ,
                pre_condition="workbook path accessible",
                post_condition="sheet metadata returned from STA thread",
                rollback_hint="read-only COM inspection",
            ),
            execute=lambda args: self.excel_summary(str(args["path"])), tier=2,
        )
        word = ToolDefinition(
            contract=ToolContract(
                name="tier2.word_create", side_effect_class=SideEffectClass.LOCAL_WRITE,
                pre_condition="target path valid", post_condition="document saved from STA thread",
                rollback_hint="remove created document file",
            ),
            execute=lambda args: self.create_word_doc(
                str(args["path"]), str(args.get("title", "")),
                [str(p) for p in args.get("paragraphs", [])],
            ),
            target_paths=lambda args: [str(args["path"])], tier=2,
        )
        return (excel, word)

    def as_tool_definitions(self) -> tuple[ToolDefinition, ...]:
        """Expose Tier 2 COM tools ready for registration in ExecutionMesh."""
        outlook = ToolDefinition(
            contract=ToolContract(
                name="tier2.outlook_draft", side_effect_class=SideEffectClass.EXTERNAL_WRITE,
                pre_condition="recipient list present; draft-only policy active",
                post_condition="draft queued without auto-sending",
                rollback_hint="discard draft entry before dispatch",
            ),
            execute=lambda args: self.queue_outlook_draft(
                [str(r) for r in args.get("to", [])],
                str(args.get("subject", "")), str(args.get("body", "")),
            ),
            tier=2,
        )
        explorer = ToolDefinition(
            contract=ToolContract(
                name="tier2.explorer_select", side_effect_class=SideEffectClass.READ,
                pre_condition="item path exists", post_condition="item highlighted in Explorer",
                rollback_hint="UI selection only",
            ),
            execute=lambda args: self.select_in_explorer(str(args["path"])), tier=2,
        )
        return (*self._office_tools(), outlook, explorer)

    def close(self) -> None:
        """Close the owned STA thread executor."""
        if self._owns_executor:
            self._executor.close()
