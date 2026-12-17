"""Lease keeping for fenced queue processing (RW-201) and error classification for retries (RW-202).

A worker claims a job and gets a fencing token. While it works, :class:`LeaseKeeper` extends the lease
from one background thread. If an extension is refused, the lease is marked lost and the worker's next
checkpoint raises :class:`~reels_wiki.storage.sqlite_queue.LeaseLost`, so it stops before writing again.
Every queue write the worker makes carries the token, so a write after the lease moved on changes nothing.
"""
from __future__ import annotations

import os
import socket
import threading
from typing import TYPE_CHECKING, Literal

import httpx

from ..storage.sqlite_queue import LeaseLost

if TYPE_CHECKING:
    from ..ingestion.queue_manager import QueueManager

ErrorClass = Literal["retryable", "permanent"]
RETRYABLE_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

__all__ = ["ErrorClass", "LeaseKeeper", "LeaseLost", "classify_error", "worker_id"]


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _status_code(exc: BaseException) -> int | None:
    for candidate in (getattr(exc, "status_code", None), getattr(getattr(exc, "response", None), "status_code", None)):
        if isinstance(candidate, int):
            return candidate
    return None


def classify_error(exc: BaseException) -> ErrorClass:
    """Transient network, timeout, rate-limit and 5xx errors are retryable; everything else is permanent.

    The cause chain is inspected, so a wrapper such as ``ExtractionError`` raised ``from`` a timeout
    is still retryable. Unknown errors are permanent: they stay ``failed`` and ``--retry-failed`` still
    picks them up, exactly as before.
    """
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen and len(seen) < 8:
        seen.add(id(cur))
        if isinstance(cur, (TimeoutError, ConnectionError, httpx.TransportError)):
            return "retryable"
        code = _status_code(cur)
        if code is not None:
            return "retryable" if code in RETRYABLE_HTTP_STATUS else "permanent"
        cur = cur.__cause__ or cur.__context__
    return "permanent"


class LeaseKeeper:
    """Heartbeats every registered lease from one daemon thread and remembers which ones were lost."""

    def __init__(self, queue: QueueManager, *, ttl_seconds: int, interval_seconds: float):
        self._queue = queue
        self._ttl = ttl_seconds
        self._interval = interval_seconds
        self._leases: dict[str, str] = {}
        self._lost: set[str] = set()
        self._mu = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> LeaseKeeper:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="reels-lease-keeper", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval + 5)
            self._thread = None

    def add(self, shortcode: str, token: str) -> None:
        with self._mu:
            self._leases[shortcode] = token
            self._lost.discard(shortcode)

    def remove(self, shortcode: str) -> None:
        with self._mu:
            self._leases.pop(shortcode, None)

    def token(self, shortcode: str) -> str | None:
        with self._mu:
            return self._leases.get(shortcode)

    def check(self, shortcode: str) -> None:
        """Checkpoint: raise ``LeaseLost`` if the lease could not be extended or another claim replaced it."""
        with self._mu:
            token = self._leases.get(shortcode)
            lost = shortcode in self._lost
        if lost or token is None:
            raise LeaseLost(f"{shortcode}: lease lost before checkpoint")
        if not self._queue.heartbeat(shortcode, token, ttl_seconds=self._ttl):
            with self._mu:
                self._lost.add(shortcode)
            raise LeaseLost(f"{shortcode}: lease lost before checkpoint")

    def beat_once(self) -> None:
        with self._mu:
            leases = [(sc, tok) for sc, tok in self._leases.items() if sc not in self._lost]
        for sc, tok in leases:
            try:
                ok = self._queue.heartbeat(sc, tok, ttl_seconds=self._ttl)
            except Exception:  # noqa: BLE001 - a busy database must not kill the keeper; the next beat retries
                continue
            if not ok:
                with self._mu:
                    self._lost.add(sc)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.beat_once()
