"""Shortcode extraction, JSONL queue, and the O(1) ``.reels_index.json`` state map."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Literal
from urllib.parse import urljoin, urlparse

import httpx
from filelock import FileLock

from ..core.models import QueueItem, QueueStatus
from ..core.utils import atomic_write_text
from ..storage.sqlite_queue import SQLiteQueueStore

IG_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am"}
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
TT_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}
_PATH_RE = re.compile(r"(?:^|/)(reels?|p|tv)/([A-Za-z0-9_-]{11})(?=/|$)")
_YT_SHORT_RE = re.compile(r"(?:^|/)shorts/([A-Za-z0-9_-]{11})(?=/|$)")
_YT_BE_RE = re.compile(r"^/([A-Za-z0-9_-]{11})(?=/|$)")
_TT_VIDEO_RE = re.compile(r"(?:^|/)(?:@[^/]+/)?(?:video|v)/(\d+)(?=/|$)")
_SHARE_SEG_RE = re.compile(r"[A-Za-z0-9_-]+")
ALL_STATUSES: tuple[str, ...] = ("pending", "processing", "processed", "skipped", "failed", "dead_letter")


def _extract_share_path(path: str) -> str | None:
    """Return validated ``<subpath>`` for ``/share/<subpath>`` in O(n) without backtracking regex."""
    parts = [p for p in path.split("/") if p]
    if "share" not in parts:
        return None
    tail = parts[parts.index("share") + 1 :]
    if not tail or not all(_SHARE_SEG_RE.fullmatch(seg) for seg in tail):
        return None
    return "/".join(tail)


def resolve_share_url(url: str, *, timeout: float = 10.0) -> str:
    """Follow Instagram ``/share/...`` redirects safely on ``www.instagram.com`` only."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    if (parsed.hostname or "").lower() not in IG_HOSTS:
        return url
    share_subpath = _extract_share_path(parsed.path)
    if not share_subpath:
        return url

    # Reconstruct from a fixed allowlisted origin so arbitrary hosts/ports/schemes cannot be probed.
    safe_url = f"https://www.instagram.com/share/{share_subpath}"
    try:
        resp = httpx.head(safe_url, follow_redirects=False, timeout=timeout)
        location = resp.headers.get("location")
        if not location and resp.status_code in (403, 405):
            resp = httpx.get(safe_url, follow_redirects=False, timeout=timeout)
            location = resp.headers.get("location")
    except httpx.HTTPError:
        return url

    if not location:
        return url
    target = urljoin("https://www.instagram.com", location)
    try:
        t_parsed = urlparse(target)
    except ValueError:
        return url
    if t_parsed.scheme not in ("http", "https") or (t_parsed.hostname or "").lower() not in IG_HOSTS:
        return url
    return target


def parse_instagram_url(url: str) -> tuple[str, str] | None:
    """Return ``(kind, shortcode)`` for any reel/post URL variant, else ``None``.

    Handles ``/reel/<id>/``, ``/reels/<id>/``, ``/p/<id>/``, ``/tv/<id>/``, ``/share/...``,
    a leading ``/<username>/`` segment, missing scheme, and tracking params such as ``?igsh=...``.
    """
    if not url or not isinstance(url, str):
        return None
    candidate = url.strip().strip("<>")
    if not candidate:
        return None
    if "://" not in candidate:
        candidate = "https://" + candidate
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    if (parsed.hostname or "").lower() not in IG_HOSTS:
        return None
    match = _PATH_RE.search(parsed.path)
    if not match and _extract_share_path(parsed.path):
        resolved = resolve_share_url(candidate)
        try:
            r_parsed = urlparse(resolved)
        except ValueError:
            return None
        if (r_parsed.hostname or "").lower() not in IG_HOSTS:
            return None
        match = _PATH_RE.search(r_parsed.path)
    if not match:
        return None
    kind = "post" if match.group(1) == "p" else "reel"
    return kind, match.group(2)


def parse_media_url(url: str) -> tuple[str, str, str] | None:
    """Return ``(platform, kind, key)`` for Instagram, YouTube Shorts, or TikTok URLs."""
    ig = parse_instagram_url(url)
    if ig:
        return "instagram", ig[0], ig[1]
    if not url or not isinstance(url, str):
        return None
    candidate = url.strip().strip("<>")
    if not candidate:
        return None
    if "://" not in candidate:
        candidate = "https://" + candidate
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host in YT_HOSTS:
        m = _YT_BE_RE.search(parsed.path) if host == "youtu.be" else _YT_SHORT_RE.search(parsed.path)
        if m:
            return "youtube", "short", f"yt_{m.group(1)}"
    elif host in TT_HOSTS:
        m = _TT_VIDEO_RE.search(parsed.path)
        if m:
            return "tiktok", "video", f"tt_{m.group(1)}"
    return None


def extract_shortcode(url: str) -> str | None:
    parsed = parse_media_url(url)
    return parsed[2] if parsed else None


def normalize_url(shortcode_or_url: str) -> str:
    """Canonical URL for Instagram Reels, YouTube Shorts, or TikTok videos."""
    parsed = parse_media_url(shortcode_or_url)
    key = parsed[2] if parsed else shortcode_or_url
    if key.startswith("yt_"):
        return f"https://www.youtube.com/shorts/{key.removeprefix('yt_')}"
    if key.startswith("tt_"):
        return f"https://www.tiktok.com/@_/video/{key.removeprefix('tt_')}"
    return f"https://www.instagram.com/reel/{key}/"


def _index_entry(item: QueueItem) -> dict:
    entry = {
        "status": item.status,
        "url": item.url,
        "note_path": item.note_path,
        "updated_at": item.updated_at,
    }
    if item.skip_reason:
        entry["skip_reason"] = item.skip_reason
    if item.error:
        entry["error"] = item.error
    return entry


class QueueManager:
    """State manager for one vault. Safe across processes (file lock) and crashes (atomic index writes)."""

    def __init__(self, vault: Path | str):
        self.vault = Path(vault).expanduser()
        self.queue_path = self.vault / "inbox" / "reels-queue.jsonl"
        self.index_path = self.vault / "sources" / ".reels_index.json"
        self.store = SQLiteQueueStore(self.vault)
        self._lock_obj: FileLock | None = None

    @property
    def _lock(self) -> FileLock:
        if self._lock_obj is None:
            self._ensure_dirs()  # the lock file lives in inbox/, which must exist first
            self._lock_obj = FileLock(str(self.vault / "inbox" / ".reels-queue.lock"))
        return self._lock_obj

    # ------------------------------------------------------------------ storage
    def _ensure_dirs(self) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        self.index_path.parent.mkdir(parents=True, exist_ok=True)

    def _append(self, item: QueueItem) -> None:
        self._ensure_dirs()
        with open(self.queue_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(item.model_dump_json() + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _ensure_migrated(self) -> int:
        if self.queue_path.exists() and not self.store.exists():
            return self.store.migrate_from_jsonl(self.queue_path)
        return 0

    def _read_jsonl(self) -> dict[str, QueueItem]:
        """Collapse the append-only log: the last line per shortcode wins; order = first enqueue."""
        items: dict[str, QueueItem] = {}
        if not self.queue_path.exists():
            return items
        with open(self.queue_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = QueueItem.model_validate_json(line)
                except ValueError:
                    continue  # tolerate a torn/corrupt line
                prev = items.get(item.shortcode)
                if prev is not None:
                    item.enqueued_at = prev.enqueued_at
                items[item.shortcode] = item
        return items

    def read_queue(self) -> dict[str, QueueItem]:
        """Return current queue items keyed by shortcode (SQLite authoritative when present)."""
        if self.store.exists():
            return self.store.read_all()
        return self._read_jsonl()

    def load_index(self) -> dict[str, dict]:
        if self.index_path.exists():
            try:
                data = json.loads(self.index_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, OSError):
                pass
        return self.rebuild_index() if (self.store.exists() or self.queue_path.exists()) else {}

    def _save_index(self, index: dict[str, dict]) -> None:
        atomic_write_text(self.index_path, json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    def rebuild_index(self) -> dict[str, dict]:
        """Recreate the index from SQLite or the queue log (self-healing if the index is lost/corrupt)."""
        with self._lock:
            index = {sc: _index_entry(it) for sc, it in self.read_queue().items()}
            if index:
                self._save_index(index)
            return index

    def export_jsonl(self, target: Path | None = None) -> int:
        """Export current SQLite queue state to portable JSONL format."""
        with self._lock:
            self._ensure_migrated()
            return self.store.export_jsonl(target or self.queue_path)

    # ------------------------------------------------------------------ enqueue
    def _enqueue_one(self, index: dict[str, dict], url: str, source: str, force: bool) -> dict:
        parsed = parse_media_url(url)
        if not parsed:
            return {"ok": False, "result": "invalid", "url": url, "shortcode": None,
                    "message": "Not a recognizable Instagram, YouTube Shorts, or TikTok URL"}
        _platform, kind, shortcode = parsed
        canonical = normalize_url(shortcode)
        existing = index.get(shortcode)
        if existing and not force:
            return {"ok": True, "result": "duplicate", "shortcode": shortcode, "url": canonical,
                    "status": existing.get("status"), "note_path": existing.get("note_path"),
                    "message": f"Already known (status: {existing.get('status')})"}
        item = QueueItem(shortcode=shortcode, url=canonical, source=source)
        if existing:
            item.note_path = existing.get("note_path")  # keep it so a forced re-run overwrites, never duplicates
        stored = self.store.upsert_job(item, event_type="enqueued", detail=f"source={source}")
        self._append(stored)
        index[shortcode] = _index_entry(stored)
        return {"ok": True, "result": "enqueued", "shortcode": shortcode, "url": canonical,
                "status": "pending", "kind": kind, "message": "Queued"}

    def enqueue(self, url: str, source: str = "manual", force: bool = False) -> dict:
        with self._lock:
            self._ensure_migrated()
            index = self.load_index()
            result = self._enqueue_one(index, url, source, force)
            if result["result"] == "enqueued":
                self._save_index(index)
            return result

    def enqueue_many(self, urls: Iterable[str], source: str = "manual", force: bool = False) -> dict[str, Any]:
        shortcodes: list[str] = []
        summary: dict[str, Any] = {"enqueued": 0, "duplicates": 0, "invalid": 0, "shortcodes": shortcodes}
        with self._lock:
            self._ensure_migrated()
            index = self.load_index()
            seen: set[str] = set()
            for url in urls:
                sc = extract_shortcode(url)
                if sc and sc in seen:
                    summary["duplicates"] += 1
                    continue
                result = self._enqueue_one(index, url, source, force)
                if result["result"] == "enqueued":
                    summary["enqueued"] += 1
                    shortcodes.append(result["shortcode"])
                    seen.add(result["shortcode"])
                elif result["result"] == "duplicate":
                    summary["duplicates"] += 1
                    seen.add(result["shortcode"])
                else:
                    summary["invalid"] += 1
            if summary["enqueued"]:
                self._save_index(index)
        return summary

    # ------------------------------------------------------------------ state
    def get_item(self, shortcode: str) -> QueueItem | None:
        if self.store.exists():
            return self.store.get_item(shortcode)
        return self._read_jsonl().get(shortcode)

    def update_status(
        self,
        shortcode: str,
        status: QueueStatus,
        *,
        note_path: str | None = None,
        skip_reason: str | None = None,
        error: str | None = None,
        count_attempt: bool = False,
        dead_letter_on_exhaustion: bool = False,
        lease_token: str | None = None,
        error_class: Literal["retryable", "permanent"] | None = None,
    ) -> QueueItem:
        """Transition a job. With ``lease_token`` the write is fenced and raises ``LeaseLost`` if stale."""
        with self._lock:
            self._ensure_migrated()
            index = self.load_index()
            if self.store.get_item(shortcode) is None:
                entry = index.get(shortcode)
                if entry is None:
                    raise KeyError(f"Unknown shortcode: {shortcode}")
                seed = QueueItem(shortcode=shortcode, url=entry["url"], note_path=entry.get("note_path"))
                self.store.upsert_job(seed, event_type="migrated", detail="seeded from index")
            updated = self.store.update_status(
                shortcode,
                status,
                note_path=note_path,
                skip_reason=skip_reason,
                error=error,
                count_attempt=count_attempt,
                dead_letter_on_exhaustion=dead_letter_on_exhaustion,
                lease_token=lease_token,
                error_class=error_class,
            )
            self._append(updated)
            index[shortcode] = _index_entry(updated)
            self._save_index(index)
            return updated

    def claim(self, shortcode: str, worker_id: str, *, ttl_seconds: int, count_attempt: bool = True) -> str | None:
        """Claim a job under a new fencing token (``None`` if another live lease holds it)."""
        with self._lock:
            self._ensure_migrated()
            index = self.load_index()
            if self.store.get_item(shortcode) is None:
                entry = index.get(shortcode)
                if entry is None:
                    raise KeyError(f"Unknown shortcode: {shortcode}")
                seed = QueueItem(shortcode=shortcode, url=entry["url"], note_path=entry.get("note_path"))
                self.store.upsert_job(seed, event_type="migrated", detail="seeded from index")
            token = self.store.claim(shortcode, worker_id, ttl_seconds=ttl_seconds, count_attempt=count_attempt)
            if token is not None:
                item = self.store.get_item(shortcode)
                if item is not None:
                    self._append(item)
                    index[shortcode] = _index_entry(item)
                    self._save_index(index)
            return token

    def requeue(self, shortcode: str, *, expected_epoch: int, reset_attempts: bool = False) -> QueueItem:
        """Epoch-checked requeue of a failed or dead-letter job; raises ``RequeueRefused`` when nothing changed."""
        with self._lock:
            self._ensure_migrated()
            updated = self.store.requeue(shortcode, expected_epoch=expected_epoch, reset_attempts=reset_attempts)
            self._append(updated)
            index = self.load_index()
            index[shortcode] = _index_entry(updated)
            self._save_index(index)
            return updated

    def heartbeat(self, shortcode: str, lease_token: str, *, ttl_seconds: int) -> bool:
        """Extend a lease; ``False`` means the lease was lost. Touches only SQLite (no index rewrite)."""
        return self.store.heartbeat(shortcode, lease_token, ttl_seconds=ttl_seconds)

    def pending(self, *, retry_failed: bool = False) -> list[QueueItem]:
        if self.store.exists():
            return self.store.pending(retry_failed=retry_failed)
        wanted = {"pending"} | ({"failed"} if retry_failed else set())
        return [i for i in self._read_jsonl().values() if i.status in wanted]

    def reset_stale_processing(self, now_iso: str | None = None, *, dead_letter_exhausted: bool = False) -> int:
        """Items left in ``processing`` by a crashed run go back to ``pending`` (or ``dead_letter`` if exhausted)."""
        with self._lock:
            self._ensure_migrated()
            if not self.store.exists():
                return 0
            rec = self.store.reclaim_expired_leases(now_iso=now_iso, dead_letter_exhausted=dead_letter_exhausted)
            items: list[QueueItem] = rec["items"]
            if items:
                index = self.load_index()
                for item in items:
                    self._append(item)
                    index[item.shortcode] = _index_entry(item)
                self._save_index(index)
            return int(rec["requeued"]) + int(rec["dead_lettered"])

    def stats(self) -> dict:
        index = self.load_index()
        counts = {s: 0 for s in ALL_STATUSES}
        for entry in index.values():
            counts[entry.get("status", "pending")] = counts.get(entry.get("status", "pending"), 0) + 1
        by_source: dict[str, int] = {}
        for item in self.read_queue().values():
            by_source[item.source] = by_source.get(item.source, 0) + 1
        stages = {"metadata": 0, "subtitles": 0, "whisper": 0, "vision": 0}
        llm_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "retries": 0}
        artifacts_count = 0
        reels_dir = self.vault / "sources" / "reels"
        if reels_dir.is_dir():
            for path in sorted(reels_dir.glob("*.json")):
                artifacts_count += 1
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                for step in data.get("steps_used") or []:
                    key = step.split(":", 1)[0]
                    if key in stages:
                        stages[key] += 1
                metrics = data.get("synthesis_metrics")
                if isinstance(metrics, dict):
                    for field in llm_usage:
                        llm_usage[field] += int(metrics.get(field) or 0)
        return {
            "vault": str(self.vault),
            "total": len(index),
            **counts,
            "by_source": by_source,
            "artifacts_count": artifacts_count,
            "stages": stages,
            "llm_usage": llm_usage,
        }


# ---------------------------------------------------------------------- module-level SDK helpers
def _resolve_vault(vault: Path | str | None) -> Path:
    if vault:
        return Path(vault)
    from ..core.config import load_config

    return load_config().vault_path


def enqueue(url: str, source: str = "manual", *, vault: Path | str | None = None, force: bool = False) -> dict:
    """Validate ``url``, extract its shortcode, dedupe against the index, append to the queue."""
    return QueueManager(_resolve_vault(vault)).enqueue(url, source, force=force)


def queue_stats(vault: Path | str | None = None) -> dict:
    return QueueManager(_resolve_vault(vault)).stats()
