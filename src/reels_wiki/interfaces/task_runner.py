"""Background task runner for the Developer Studio (S4).

``POST /process`` runs inside its request thread until the batch ends. The Studio instead starts a task here
and polls it. Only one task runs at a time, so the per-vault process lock (D12) is never contended by the
Studio itself; a task that still meets the lock (a CLI run in another terminal) ends with that error.

The registry lives in memory and is lost on restart, by design: the queue and the library stay the only
sources of truth, and a task only records what ``process_queue()`` and ``reprocess()`` already report.
"""
from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from typing import Any, Callable

from ..core.config import Config
from ..core.models import utcnow_iso
from ..core.utils import redact_secrets
from ..pipeline.runner import process_queue, reprocess
from .studio_api import redact_tree

TASK_KINDS = ("process", "reprocess")
MAX_TASKS_KEPT = 20
MAX_EVENTS_PER_TASK = 500


class TaskBusy(RuntimeError):
    """A task is already running; the caller should wait for it."""

    def __init__(self, running_id: str):
        super().__init__(f"task {running_id} is still running")
        self.running_id = running_id


def _validate(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    """Return the keyword arguments for the runner call, or raise ``ValueError``."""
    if kind == "process":
        limit = params.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
            raise ValueError("'limit' must be a non-negative integer")
        return {"limit": limit, "retry_failed": bool(params.get("retry_failed", False)),
                "re_extract": bool(params.get("force", False))}
    if kind == "reprocess":
        sc = params.get("shortcode")
        all_items = bool(params.get("all", False))
        if all_items:
            return {"shortcodes": None, "all_items": True}
        if not isinstance(sc, str) or not sc.strip():
            raise ValueError("reprocess needs 'shortcode' or 'all': true")
        return {"shortcodes": [sc.strip()], "all_items": False}
    raise ValueError(f"unknown task kind {kind!r} (expected one of {', '.join(TASK_KINDS)})")


class TaskRunner:
    """Run one queue task at a time in a daemon thread and keep the last ``MAX_TASKS_KEPT`` in memory."""

    def __init__(self, cfg: Config, *, runners: dict[str, Callable[..., dict]] | None = None):
        self._cfg = cfg
        self._lock = threading.Lock()
        self._tasks: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._running: str | None = None
        self._threads: dict[str, threading.Thread] = {}
        self._runners: dict[str, Callable[..., dict]] = runners or {
            "process": lambda cfg, on_event, **kw: process_queue(cfg=cfg, on_event=on_event, **kw),
            "reprocess": lambda cfg, on_event, **kw: reprocess(cfg, on_event=on_event, **kw),
        }

    @property
    def running_id(self) -> str | None:
        with self._lock:
            return self._running

    def submit(self, kind: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start a task and return its view. Raises ``ValueError`` on bad input, ``TaskBusy`` if one runs."""
        kwargs = _validate(kind, params or {})
        task_id = "task_" + secrets.token_hex(6)
        with self._lock:
            if self._running is not None:
                raise TaskBusy(self._running)
            task: dict[str, Any] = {
                "task_id": task_id, "kind": kind, "params": redact_tree(params or {}), "status": "running",
                "created_at": utcnow_iso(), "finished_at": None, "events": [], "events_dropped": 0,
                "result": None, "error": None,
            }
            self._tasks[task_id] = task
            while len(self._tasks) > MAX_TASKS_KEPT:
                oldest = next(iter(self._tasks))
                if oldest == task_id:
                    break
                self._tasks.pop(oldest)
            self._running = task_id
            thread = threading.Thread(target=self._run, args=(task_id, kind, kwargs), name=f"studio-{task_id}",
                                      daemon=True)
            self._threads[task_id] = thread
        thread.start()
        return self.get(task_id) or {}

    def _on_event(self, task_id: str, event: dict[str, Any]) -> None:
        entry = {"at": utcnow_iso(), **redact_tree(event)}
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            if len(task["events"]) >= MAX_EVENTS_PER_TASK:
                task["events_dropped"] += 1
                return
            task["events"].append(entry)

    def _run(self, task_id: str, kind: str, kwargs: dict[str, Any]) -> None:
        result: dict[str, Any] | None = None
        error: str | None = None
        try:
            result = self._runners[kind](self._cfg, lambda ev: self._on_event(task_id, ev), **kwargs)
        except Exception as exc:  # a task must never take the server down
            error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                lock_error = result.get("error") if isinstance(result, dict) else None
                message = error or (str(lock_error) if lock_error else None)
                task["result"] = redact_tree(result)
                task["error"] = redact_secrets(message) if message else None
                task["status"] = "failed" if task["error"] else "succeeded"
                task["finished_at"] = utcnow_iso()
            self._running = None
            self._threads.pop(task_id, None)

    def get(self, task_id: str, *, events_since: int = 0) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            view = dict(task)
            view["event_count"] = len(task["events"])
            view["events"] = list(task["events"][max(events_since, 0):])
            return view

    def list(self) -> dict[str, Any]:
        with self._lock:
            tasks = [
                {k: v for k, v in t.items() if k not in ("events", "result")} | {"event_count": len(t["events"])}
                for t in reversed(self._tasks.values())
            ]
            return {"running": self._running, "tasks": tasks}

    def wait(self, task_id: str, timeout: float | None = None) -> bool:
        """Block until the task ends (tests and CLI only). ``True`` if it is no longer running."""
        with self._lock:
            thread = self._threads.get(task_id)
        if thread is not None:
            thread.join(timeout)
        with self._lock:
            return self._running != task_id


__all__ = ["MAX_EVENTS_PER_TASK", "MAX_TASKS_KEPT", "TASK_KINDS", "TaskBusy", "TaskRunner"]
