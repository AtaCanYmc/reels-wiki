"""Minimal stdlib HTTP ingest server shared by Apple Shortcuts and browser extensions."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..core.config import Config, ConfigError, load_config
from ..core.utils import redact_secrets
from ..ingestion.queue_manager import QueueManager, enqueue, queue_stats
from ..library import api as library_api
from ..library.items import StaleItem, review_item
from ..library.store import LibraryStore
from ..pipeline.runner import process_queue, reprocess
from ..storage.sqlite_queue import RequeueRefused
from ..vault.digest import generate_digest
from ..vault.search import search_vault
from . import config_manager, provider_service, setup_service, studio_api
from .setup_service import SetupPaths
from .task_runner import TaskBusy, TaskRunner

logger = logging.getLogger("reels_wiki.http")
_MAX_BODY_BYTES = 16 * 1024
_MAX_CONFIG_BODY_BYTES = 2 * config_manager.MAX_FILE_BYTES + 16 * 1024
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_ALLOWED_EXTENSION_ORIGIN_RE = re.compile(r"(?:chrome|moz|safari-web)-extension://[A-Za-z0-9._-]+")
_ALLOWED_STATIC_ORIGINS = {"app://obsidian.md"}
# Sent with every response (Studio S0). JSON gets a CSP that allows nothing; HTML pages get their own.
_COMMON_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
)
_JSON_CSP = "default-src 'none'; frame-ancestors 'none'"
_NO_VAULT_ERROR = "this route reads or writes Obsidian notes and needs vault_path (only library_path is set)"
# The legacy dashboard is one inline page, so it keeps inline script and style; framing is still refused.
_DASHBOARD_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


class ReelsHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying the resolved auth token for local inspection/tests."""

    auth_token: str | None = None
    task_runner: TaskRunner | None = None
    # Setup wizard: a server with no usable config serves only the Studio page and /v1/setup/*. When the CLI
    # owns the serve loop (``reels-sync studio``) it sets ``reloadable``; a saved setup then asks for a reload.
    setup_mode: bool = False
    reloadable: bool = False
    reload_request: dict[str, Any] | None = None


def _extract_hostname(host_header: str) -> str:
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    return raw.split(":", 1)[0]


def make_http_server(
    cfg: Config | None,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
    allowed_origins: set[str] | None = None,
    allow_insecure_no_auth: bool = False,
    setup_paths: SetupPaths | None = None,
) -> ReelsHTTPServer:
    """Create a configured ``ReelsHTTPServer`` without starting its loop.

    With ``cfg=None`` the server runs in setup mode: only ``/health``, the Studio page and the setup wizard routes
    answer, and the wizard may save a configuration (Studio setup wizard)."""
    resolved_token = token if token is not None else os.getenv("REELS_WIKI_HTTP_TOKEN") or None
    auto_generated = False
    if host not in _LOOPBACK_HOSTS and not resolved_token:
        raise ConfigError("REELS_WIKI_HTTP_TOKEN is required when binding to a non-loopback host")
    if resolved_token is None and not allow_insecure_no_auth:
        resolved_token = secrets.token_urlsafe(32)
        auto_generated = True

    setup_mode = cfg is None
    paths = setup_paths or setup_service.default_setup_paths()
    # In setup mode nothing but the setup routes runs, so this stand-in config is never used for I/O.
    resolved_cfg = cfg if cfg is not None else Config.model_validate(
        {"vault_path": str(Path(tempfile.gettempdir()) / "reels-wiki-setup-mode")})
    vault: Path = resolved_cfg.vault_path
    library: Path = resolved_cfg.library_root  # queue and artifacts; equals the vault unless library_path is set
    allowed_hosts = _LOOPBACK_HOSTS | {host.lower().strip("[]")}
    extra_origins = {o.rstrip("/") for o in (allowed_origins or set()) if o}
    task_runner = TaskRunner(resolved_cfg)

    class _IngestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            if resolved_cfg.http_access_logs:
                logger.info("%s - %s", self.address_string(), format % args)

        def _host_allowed(self) -> bool:
            host_hdr = self.headers.get("Host", "")
            if not host_hdr:
                return True
            return _extract_hostname(host_hdr) in allowed_hosts

        def _origin_allowed(self, origin: str) -> bool:
            if "\r" in origin or "\n" in origin:
                return False
            clean = origin.strip().rstrip("/")
            if not clean:
                return True
            if clean in extra_origins or clean in _ALLOWED_STATIC_ORIGINS:
                return True
            if _ALLOWED_EXTENSION_ORIGIN_RE.fullmatch(clean):
                return True
            return clean in self._local_origins()

        def _local_origins(self) -> set[str]:
            actual_port = getattr(self.server, "server_port", port)
            return {f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}", f"http://[::1]:{actual_port}"}

        def _write_allowed(self) -> bool:
            """Studio S4 write routes: token checked by the caller; also http.write_api and a loopback Origin."""
            if not resolved_cfg.http.write_api:
                self._send_json(403, {"api_version": library_api.API_VERSION, "error": "write API disabled",
                                      "hint": "set http.write_api: true in config.yaml (or use reels-sync studio --mock)"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().rstrip("/") not in self._local_origins():
                self._send_json(403, {"api_version": library_api.API_VERSION,
                                      "error": "write routes accept only this server's own loopback origin"})
                return False
            return True

        def _send_cors_headers(self) -> None:
            origin = self.headers.get("Origin", "").strip()
            if origin and self._origin_allowed(origin):
                safe_origin = origin.replace("\r", "").replace("\n", "")
                self.send_header("Access-Control-Allow-Origin", safe_origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Key")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def _send_security_headers(self, csp: str) -> None:
            for name, value in _COMMON_SECURITY_HEADERS:
                self.send_header(name, value)
            self.send_header("Content-Security-Policy", csp)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers(_JSON_CSP)
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)

        def _send_page(self, body: bytes, content_type: str, csp: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers(csp)
            self.end_headers()
            self.wfile.write(body)

        def _check_security_headers(self, *, reject_bad_origin: bool) -> bool:
            if not self._host_allowed():
                self._send_json(403, {"error": "Forbidden host"})
                return False
            origin = self.headers.get("Origin", "").strip()
            if reject_bad_origin and origin and not self._origin_allowed(origin):
                self._send_json(403, {"error": "Forbidden origin"})
                return False
            return True

        def _authorized(self) -> bool:
            if not resolved_token:
                return True
            auth = self.headers.get("Authorization", "")
            candidate = auth[7:].strip() if auth.startswith("Bearer ") else self.headers.get("X-API-Key", "").strip()
            return bool(candidate) and hmac.compare_digest(candidate, resolved_token)

        def _read_json_body(self, *, allow_empty: bool = False, max_bytes: int = _MAX_BODY_BYTES) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length == 0 and allow_empty:
                return {}
            if length <= 0 or length > max_bytes:
                self._send_json(400, {"error": "Invalid or oversized request body"})
                return None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "Invalid JSON body"})
                return None
            if not isinstance(data, dict):
                self._send_json(400, {"error": "JSON body must be an object"})
                return None
            return data

        def _parse_int(self, raw: object, field: str, default: int | None) -> tuple[bool, int | None]:
            if raw is None:
                return True, default
            if isinstance(raw, bool) or not isinstance(raw, (int, str)):
                self._send_json(400, {"error": f"Invalid integer field '{field}'"})
                return False, None
            try:
                return True, int(raw)
            except ValueError:
                self._send_json(400, {"error": f"Invalid integer field '{field}'"})
                return False, None

        def do_OPTIONS(self) -> None:  # noqa: N802
            if not self._check_security_headers(reject_bad_origin=True):
                return
            self.send_response(204)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_security_headers(reject_bad_origin=False):
                return
            parsed = urlsplit(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route == "/health":
                self._send_json(200, {"ok": True, "setup_mode": True} if setup_mode else {"ok": True})
                return
            if setup_mode and route == "/":
                self.send_response(302)
                self.send_header("Location", "/studio")
                self.send_header("Content-Length", "0")
                self._send_security_headers(_JSON_CSP)
                self.end_headers()
                return
            if route == "/":
                self._send_page(_DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8", _DASHBOARD_CSP)
                return
            if route in ("/studio", "/studio/") or route.startswith("/studio/"):
                name = route[len("/studio/"):] if route.startswith("/studio/") else ""
                asset = studio_api.studio_asset(name or "index.html")
                if asset is None:
                    self._send_json(404, {"error": "Not found"})
                    return
                self._send_page(asset[0], asset[1], studio_api.STUDIO_CSP)
                return
            if route.startswith("/v1/"):
                if not self._authorized():
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                if route.startswith("/v1/setup/"):
                    self._handle_setup_get(route)
                    return
                if route.startswith("/v1/config/"):
                    self._handle_config(route, qs, None)
                    return
                if setup_mode:
                    self._setup_required()
                    return
                self._handle_v1(route, qs)
                return
            if setup_mode:
                self._setup_required()
                return
            if route not in {"/stats", "/queue", "/search"}:
                self._send_json(404, {"error": "Not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return

            if route == "/stats":
                self._send_json(200, queue_stats(vault=library))
            elif route == "/queue":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 20)
                if not ok:
                    return
                status_filter = qs.get("status", [None])[0]
                items = list(QueueManager(library).read_queue().values())
                if status_filter:
                    items = [i for i in items if i.status == status_filter]
                items.sort(key=lambda i: i.updated_at, reverse=True)
                items = items[: max(limit if limit is not None else 20, 0)]
                dumped = []
                for item in items:
                    row = item.model_dump(mode="json")
                    for key in ("error", "last_error"):
                        if row.get(key):
                            row[key] = redact_secrets(str(row[key]))
                    dumped.append(row)
                self._send_json(200, {"count": len(dumped), "items": dumped})
            else:
                q = (qs.get("q", [""])[0] or "").strip()
                if not q:
                    self._send_json(400, {"error": "Missing query parameter 'q'"})
                    return
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 10)
                if not ok:
                    return
                if not resolved_cfg.has_vault:
                    self._send_json(409, {"error": _NO_VAULT_ERROR, "hint": "use /v1/library/search"})
                    return
                self._send_json(200, search_vault(vault, q, limit=limit if limit is not None else 10))

        def _handle_v1(self, route: str, qs: dict[str, list[str]]) -> None:
            """Read-only API v1 over the library (AR-7). The unversioned routes above are v0 and unchanged."""
            if route.startswith("/v1/ai/"):
                self._handle_ai_get(route, qs)
                return
            if route.startswith("/v1/system/"):
                self._handle_system(route, qs)
                return
            if route == "/v1/queue/jobs" or route.startswith("/v1/queue/jobs/"):
                self._handle_queue(route, qs)
                return
            if route == "/v1/tasks" or route.startswith("/v1/tasks/"):
                self._handle_tasks_get(route, qs)
                return
            if route == "/v1/sandbox/faults":
                if not studio_api.sandbox_enabled(resolved_cfg):
                    self._send_json(404, {"error": "Not found"})
                    return
                self._send_json(200, {"api_version": library_api.API_VERSION, **studio_api.sandbox_faults()})
                return
            store = LibraryStore(library)
            if route == "/v1/stats":
                self._send_json(200, {"api_version": library_api.API_VERSION, **queue_stats(vault=library)})
                return
            if route == "/v1/library/search/explain":
                q = (qs.get("q", [""])[0] or "").strip()
                if not q:
                    self._send_json(400, {"api_version": library_api.API_VERSION, "error": "Missing query parameter 'q'"})
                    return
                self._send_json(200, library_api.explain_search(store, q))
                return
            if route == "/v1/library/eval":
                try:
                    payload = studio_api.run_retrieval_eval()
                except studio_api.EvalBusy as exc:
                    self._send_json(409, {"api_version": library_api.API_VERSION, "error": str(exc)})
                    return
                self._send_json(200, {"api_version": library_api.API_VERSION, **payload})
                return
            if route == "/v1/library/search":
                q = (qs.get("q", [""])[0] or "").strip()
                if not q:
                    self._send_json(400, {"error": "Missing query parameter 'q'"})
                    return
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 10)
                if ok:
                    rejected = (qs.get("include_rejected", ["0"])[0] or "0").lower() in ("1", "true", "yes")
                    self._send_json(200, library_api.search_library(store, q, limit=limit, include_rejected=rejected))
                return
            if route == "/v1/library/sources":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 20)
                ok2, offset = self._parse_int(qs.get("offset", [None])[0], "offset", 0) if ok else (False, None)
                if ok and ok2:
                    self._send_json(200, library_api.list_sources(store, limit=limit, offset=offset or 0))
                return
            if route.startswith("/v1/library/sources/") and route.endswith("/runs") and len(route) > len("/v1/library/sources//runs"):
                key = unquote(route[len("/v1/library/sources/"):-len("/runs")])
                found = library_api.list_runs(store, key)
                if found is None:
                    self._send_json(404, {"api_version": library_api.API_VERSION, "error": "unknown source"})
                else:
                    self._send_json(200, found)
                return
            if route == "/v1/library/items":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 50)
                ok2, offset = self._parse_int(qs.get("offset", [None])[0], "offset", 0) if ok else (False, None)
                if not (ok and ok2):
                    return
                try:
                    payload = library_api.list_items(
                        store, review_status=qs.get("review_status", [None])[0] or None,
                        lifecycle=qs.get("lifecycle", [None])[0] or None, source_id=qs.get("source_id", [None])[0] or None,
                        limit=limit, offset=offset or 0)
                except ValueError as exc:
                    self._send_json(400, {"api_version": library_api.API_VERSION, "error": str(exc)})
                    return
                self._send_json(200, payload)
                return
            if route.startswith("/v1/library/items/") and route.endswith("/reviews") and len(route) > len("/v1/library/items//reviews"):
                found = library_api.item_reviews(store, unquote(route[len("/v1/library/items/"):-len("/reviews")]))
                if found is None:
                    self._send_json(404, {"api_version": library_api.API_VERSION, "error": "unknown item"})
                else:
                    self._send_json(200, found)
                return
            if route == "/v1/library/run-metrics":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 2000)
                if ok:
                    self._send_json(200, library_api.run_metrics(store, limit=limit))
                return
            for prefix, getter, kind in (
                ("/v1/library/sources/", library_api.get_source, "source"),
                ("/v1/library/items/", library_api.get_item, "item"),
                ("/v1/library/runs/", library_api.get_run, "run"),
                ("/v1/library/evidence/", library_api.get_evidence, "evidence"),
            ):
                if route.startswith(prefix) and len(route) > len(prefix):
                    key = unquote(route[len(prefix):])
                    found = getter(store, key)
                    if found is None:
                        self._send_json(404, {"api_version": library_api.API_VERSION, "error": f"unknown {kind}"})
                    else:
                        self._send_json(200, found)
                    return
            self._send_json(404, {"error": "Not found"})

        def _handle_system(self, route: str, qs: dict[str, list[str]]) -> None:
            """Read-only diagnostics for the Studio (S0). Every string is redacted before it is sent."""
            version = {"api_version": library_api.API_VERSION}
            if route == "/v1/system/health":
                deep = (qs.get("deep", ["0"])[0] or "0").lower() in ("1", "true", "yes")
                payload = studio_api.system_health(resolved_cfg, deep=deep)
            elif route == "/v1/system/config":
                payload = studio_api.system_config(resolved_cfg)
            elif route == "/v1/system/providers":
                payload = studio_api.system_providers(resolved_cfg)
            elif route == "/v1/system/storage":
                payload = studio_api.system_storage(resolved_cfg)
            elif route == "/v1/system/logs":
                ok, since = self._parse_int(qs.get("since", [None])[0], "since", 0)
                ok2, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 200) if ok else (False, None)
                if not (ok and ok2):
                    return
                try:
                    payload = studio_api.system_logs(since=since or 0, level=qs.get("level", ["DEBUG"])[0] or "DEBUG",
                                                     limit=limit or 200)
                except ValueError as exc:
                    self._send_json(400, {**version, "error": str(exc)})
                    return
            else:
                self._send_json(404, {"error": "Not found"})
                return
            self._send_json(200, studio_api.redact_tree({**version, **payload}))

        def _handle_queue(self, route: str, qs: dict[str, list[str]]) -> None:
            """Read-only Queue Inspector routes (Studio S1). Lease tokens appear only as fingerprints."""
            version = {"api_version": library_api.API_VERSION}
            if route == "/v1/queue/jobs":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 50)
                ok2, offset = self._parse_int(qs.get("offset", [None])[0], "offset", 0) if ok else (False, None)
                if not (ok and ok2):
                    return
                try:
                    payload = studio_api.queue_jobs(resolved_cfg, status=qs.get("status", [None])[0] or None,
                                                    limit=limit or 50, offset=offset or 0)
                except ValueError as exc:
                    self._send_json(400, {**version, "error": str(exc)})
                    return
                self._send_json(200, studio_api.redact_tree({**version, **payload}))
                return
            rest = unquote(route[len("/v1/queue/jobs/"):])
            shortcode, _, tail = rest.partition("/")
            if not shortcode or tail not in ("", "events"):
                self._send_json(404, {"error": "Not found"})
                return
            if tail == "events":
                ok, limit = self._parse_int(qs.get("limit", [None])[0], "limit", 200)
                if not ok:
                    return
                found = studio_api.queue_job_events(resolved_cfg, shortcode, limit=limit or 200)
            else:
                found = studio_api.queue_job(resolved_cfg, shortcode)
            if found is None:
                self._send_json(404, {**version, "error": "unknown job"})
                return
            self._send_json(200, studio_api.redact_tree({**version, **found}))

        def _handle_tasks_get(self, route: str, qs: dict[str, list[str]]) -> None:
            version = {"api_version": library_api.API_VERSION}
            if route == "/v1/tasks":
                self._send_json(200, {**version, "write_api": resolved_cfg.http.write_api,
                                      "sandbox_tools": studio_api.sandbox_enabled(resolved_cfg), **task_runner.list()})
                return
            ok, since = self._parse_int(qs.get("since", [None])[0], "since", 0)
            if not ok:
                return
            found = task_runner.get(unquote(route[len("/v1/tasks/"):]), events_since=since or 0)
            if found is None:
                self._send_json(404, {**version, "error": "unknown task"})
                return
            self._send_json(200, {**version, "task": found})

        # ------------------------------------------------------------------ setup wizard
        def _setup_required(self) -> None:
            self._send_json(503, {"api_version": library_api.API_VERSION, "error": "setup required", "setup_required": True,
                                  "hint": "open /studio to run the setup wizard"})

        def _setup_info(self) -> dict[str, Any]:
            return {
                "api_version": library_api.API_VERSION,
                "setup_mode": setup_mode,
                "can_save": setup_mode or (resolved_cfg.http.write_api and not resolved_cfg.mock.enabled),
                "mock": (not setup_mode) and resolved_cfg.mock.enabled,
                "reloadable": bool(getattr(self.server, "reloadable", False)),
            }

        def _handle_setup_get(self, route: str) -> None:
            if route == "/v1/setup/state":
                self._send_json(200, {**self._setup_info(), **studio_api.redact_tree(setup_service.setup_state(paths))})
            elif route == "/v1/setup/diagnostics":
                self._send_json(200, {**self._setup_info(), **studio_api.redact_tree(setup_service.diagnostics(paths))})
            else:
                self._send_json(404, {"error": "Not found"})

        def _handle_setup_post(self, route: str) -> None:
            """Wizard routes. All need the token and no foreign Origin. Saving also needs setup mode (no usable
            config) or http.write_api, and is refused while the Studio runs a mock sandbox."""
            version = {"api_version": library_api.API_VERSION}
            if route not in ("/v1/setup/validate", "/v1/setup/apply", "/v1/setup/verify", "/v1/setup/providers/test"):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().rstrip("/") not in self._local_origins():
                self._send_json(403, {**version, "error": "setup routes accept only this server's own loopback origin"})
                return
            data = self._read_json_body(allow_empty=route == "/v1/setup/verify")
            if data is None:
                return
            info = self._setup_info()
            try:
                if route == "/v1/setup/validate":
                    draft = setup_service.parse_draft(data.get("draft"))
                    result = {"validation": setup_service.validate_draft(draft, paths),
                              "diagnostics": setup_service.diagnostics(paths, draft)}
                    self._send_json(200, {**info, **studio_api.redact_tree(result)})
                elif route == "/v1/setup/providers/test":
                    provider = data.get("provider")
                    key = data.get("api_key")
                    base = data.get("ollama_base_url")
                    custom = data.get("custom")
                    result = setup_service.check_provider(
                        paths, str(provider or ""), api_key=key if isinstance(key, str) else None,
                        ollama_base_url=base if isinstance(base, str) else None, offline=info["mock"],
                        custom=custom if isinstance(custom, dict) else None)
                    self._send_json(200, {**info, **result})
                elif route == "/v1/setup/verify":
                    self._send_json(200, {**info, **studio_api.redact_tree(setup_service.verify_install(paths))})
                else:
                    self._setup_apply(data, info)
            except setup_service.SetupInvalid as exc:
                self._send_json(400, {**version, "error": "invalid setup", "errors": exc.errors})
            except setup_service.SetupConflict as exc:
                self._send_json(409, {**version, "error": str(exc), "reason": exc.reason,
                                      "current_sha256": exc.current_sha256})
            except setup_service.SetupError as exc:
                self._send_json(exc.status, {**version, "error": redact_secrets(str(exc))})

        def _setup_apply(self, data: dict[str, Any], info: dict[str, Any]) -> None:
            if info["mock"]:
                raise setup_service.SetupRefused(
                    "the Studio is running a mock sandbox; start reels-sync studio --setup to change the real setup")
            if not info["can_save"]:
                self._send_json(403, {"api_version": library_api.API_VERSION, "error": "saving the setup is disabled",
                                      "hint": "start reels-sync studio --setup, or set http.write_api: true"})
                return
            draft = setup_service.parse_draft(data.get("draft"))
            expected = data.get("expected_config_sha256")
            result = setup_service.apply_setup(paths, draft, overwrite=bool(data.get("overwrite", False)),
                                               expected_config_sha256=expected if isinstance(expected, str) else None)
            reload = result.pop("reload", None)
            server = self.server
            reloading = bool(reload and getattr(server, "reloadable", False))
            result["reloading"] = reloading
            result["restart_required"] = bool(reload) and not reloading
            self._send_json(200, {**info, **studio_api.redact_tree(result)})
            if reloading:
                server.reload_request = reload  # type: ignore[attr-defined]
                threading.Thread(target=server.shutdown, daemon=True).start()

        # ------------------------------------------------------------------ configuration manager
        def _config_gate(self) -> bool:
            """Token always; a loopback client unless http.config_editor is remote; no foreign Origin, even to read."""
            version = {"api_version": library_api.API_VERSION}
            mode = resolved_cfg.http.config_editor
            if mode == "off" and not setup_mode:
                self._send_json(404, {"error": "Not found"})
                return False
            if not resolved_token:
                self._send_json(403, {**version, "error": "the configuration manager needs an API token",
                                      "hint": "start the server without disabling authentication"})
                return False
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return False
            client = str(self.client_address[0] if self.client_address else "")
            if client.startswith("::ffff:"):
                client = client[len("::ffff:"):]
            if mode != "remote" and not (client.startswith("127.") or client == "::1"):
                self._send_json(403, {**version, "error": "the configuration manager answers only on this computer",
                                      "hint": "set http.config_editor: remote to allow token-authenticated remote clients"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().rstrip("/") not in self._local_origins():
                self._send_json(403, {**version, "error": "configuration routes accept only this server's own origin"})
                return False
            return True

        def _config_info(self) -> dict[str, Any]:
            info = self._setup_info()
            return {**info, "config_editor": resolved_cfg.http.config_editor}

        def _handle_config(self, route: str, qs: dict[str, list[str]], method: str | None) -> None:
            if not self._config_gate():
                return
            info = self._config_info()
            version = {"api_version": library_api.API_VERSION}
            runtime = None if setup_mode else resolved_cfg
            reloadable = bool(info["reloadable"])
            def q(name: str) -> str | None:
                return (qs.get(name) or [""])[0] or None
            try:
                if method is None:
                    getters: dict[str, Any] = {
                        "/v1/config/state": lambda: config_manager.state(paths, runtime),
                        "/v1/config/file": lambda: config_manager.read_file(paths, q("file")),
                        "/v1/config/schema": lambda: config_manager.schema_view(paths, runtime),
                        "/v1/config/environment": lambda: config_manager.environment(paths),
                        "/v1/config/conflicts": lambda: config_manager.conflicts(paths, runtime),
                        "/v1/config/history": lambda: config_manager.history(paths, q("file")),
                        "/v1/config/history/diff": lambda: config_manager.version_diff(paths, q("version")),
                    }
                    getter = getters.get(route)
                    if getter is None:
                        self._send_json(404, {"error": "Not found"})
                        return
                    self._send_json(200, {**info, **studio_api.redact_tree(getter())})
                    return
                if route not in ("/v1/config/preview", "/v1/config/save", "/v1/config/secrets", "/v1/config/rollback",
                                 "/v1/config/reload"):
                    self._send_json(404, {"error": "Not found"})
                    return
                data = self._read_json_body(allow_empty=route == "/v1/config/reload", max_bytes=_MAX_CONFIG_BODY_BYTES)
                if data is None:
                    return
                if route == "/v1/config/preview":
                    self._send_json(200, {**info, **studio_api.redact_tree(config_manager.preview(paths, data, reloadable=reloadable))})
                    return
                if info["mock"] or not info["can_save"]:
                    self._send_json(403, {**version, "error": "saving the configuration is disabled",
                                          "hint": "the Studio is running a mock sandbox; start reels-sync studio --setup to change the "
                                                  "real configuration" if info["mock"] else
                                                  "set http.write_api: true, or start reels-sync studio --setup"})
                    return
                if route == "/v1/config/reload":
                    self._config_reload(info)
                    return
                action = {"/v1/config/save": config_manager.save, "/v1/config/secrets": config_manager.set_secret,
                          "/v1/config/rollback": config_manager.rollback}[route]
                result = action(paths, data, reloadable=reloadable)
                self._send_json(200, {**info, **studio_api.redact_tree(result)})
            except config_manager.ConfigManagerError as exc:
                self._send_json(exc.status, {**version, "error": redact_secrets(str(exc)), "reason": exc.reason,
                                             **studio_api.redact_tree(exc.extra)})
            except setup_service.SetupBusy as exc:
                self._send_json(409, {**version, "error": str(exc), "reason": "busy"})

        def _config_reload(self, info: dict[str, Any]) -> None:
            server = self.server
            if not getattr(server, "reloadable", False):
                self._send_json(409, {"api_version": library_api.API_VERSION, "error": "this server cannot reload itself",
                                      "reason": "restart_required", "restart_required": True,
                                      "hint": "stop the server (Ctrl+C) and start it again to apply the configuration"})
                return
            self._send_json(200, {**info, "reloading": True, "restart_required": False})
            server.reload_request = {"config": True}  # type: ignore[attr-defined]
            threading.Thread(target=server.shutdown, daemon=True).start()

        def _handle_v1_write(self, route: str) -> None:
            """Studio S4 write routes. Every one needs the token, http.write_api and no foreign Origin."""
            version = {"api_version": library_api.API_VERSION}
            is_requeue = route.startswith("/v1/queue/jobs/") and route.endswith("/requeue")
            is_review = route.startswith("/v1/library/items/") and route.endswith("/review")
            is_sandbox = route.startswith("/v1/sandbox/")
            if is_sandbox and not studio_api.sandbox_enabled(resolved_cfg):
                self._send_json(404, {"error": "Not found"})  # fault injection never exists outside a mock sandbox
                return
            if route not in ("/v1/captures", "/v1/tasks") and not (is_requeue or is_review or is_sandbox):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return
            if not self._write_allowed():
                return
            data = self._read_json_body(allow_empty=route == "/v1/tasks")
            if data is None:
                return
            if route == "/v1/captures":
                url = data.get("url")
                if not isinstance(url, str) or not url.strip():
                    self._send_json(400, {**version, "error": "Missing string field 'url'"})
                    return
                res = studio_api.capture(resolved_cfg, url, dry_run=bool(data.get("dry_run", False)))
                self._send_json(400 if res.get("result") == "invalid" else 200, studio_api.redact_tree({**version, **res}))
                return
            if route == "/v1/tasks":
                kind = data.get("kind")
                try:
                    task = task_runner.submit(str(kind or ""), {k: v for k, v in data.items() if k != "kind"})
                except TaskBusy as exc:
                    self._send_json(409, {**version, "error": str(exc), "running": exc.running_id})
                    return
                except ValueError as exc:
                    self._send_json(400, {**version, "error": str(exc)})
                    return
                self._send_json(202, {**version, "task": task})
                return
            if is_review:
                self._review_item(unquote(route[len("/v1/library/items/"):-len("/review")]), data)
                return
            if is_sandbox:
                self._sandbox_write(route, data)
                return
            shortcode = unquote(route[len("/v1/queue/jobs/"):-len("/requeue")])
            ok, epoch = self._parse_int(data.get("expected_epoch"), "expected_epoch", None)
            if not ok:
                return
            if not shortcode or "/" in shortcode or epoch is None:
                self._send_json(400, {**version, "error": "requeue needs a shortcode and an integer 'expected_epoch'"})
                return
            try:
                res = studio_api.queue_requeue(resolved_cfg, shortcode, expected_epoch=epoch,
                                               reset_attempts=bool(data.get("reset_attempts", False)))
            except RequeueRefused as exc:
                self._send_json(404 if exc.reason == "not_found" else 409,
                                {**version, "error": str(exc), "reason": exc.reason, "status": exc.status,
                                 "lease_epoch": exc.lease_epoch})
                return
            self._send_json(200, studio_api.redact_tree({**version, **res}))

        def _review_item(self, item_id: str, data: dict[str, Any]) -> None:
            """Studio S5: accept, reject, edit or restore one item, refused with 409 if it changed since it was read."""
            version = {"api_version": library_api.API_VERSION}
            edits = data.get("edits")
            expected_rev = data.get("expected_revision")
            expected_at = data.get("expected_updated_at")
            if not isinstance(data.get("action"), str) or (edits is not None and not isinstance(edits, dict)):
                self._send_json(400, {**version, "error": "review needs a string 'action' and, for edit, an 'edits' object"})
                return
            if not isinstance(expected_rev, str) and not isinstance(expected_at, str):
                self._send_json(400, {**version, "error": "send 'expected_revision' (or 'expected_updated_at') from the item you read"})
                return
            store = LibraryStore(library)
            if library_api.get_item(store, item_id) is None:
                self._send_json(404, {**version, "error": "unknown item"})
                return
            try:
                review_item(store, item_id, data["action"], edits or None,
                            expected_revision=expected_rev if isinstance(expected_rev, str) else None,
                            expected_updated_at=expected_at if isinstance(expected_at, str) else None)
            except StaleItem as exc:
                self._send_json(409, {**version, "error": str(exc), "reason": "stale", "revision": exc.revision,
                                      "updated_at": exc.updated_at})
                return
            except ValueError as exc:
                self._send_json(400, {**version, "error": str(exc)})
                return
            self._send_json(200, library_api.get_item(store, item_id) or version)

        def _sandbox_write(self, route: str, data: dict[str, Any]) -> None:
            """Studio S7: scripted faults and simulated lease expiry, only in a mock sandbox."""
            version = {"api_version": library_api.API_VERSION}
            try:
                if route == "/v1/sandbox/faults":
                    self._send_json(200, {**version, **studio_api.sandbox_script_fault(data)})
                    return
                for prefix, suffix, action in (("/v1/sandbox/leases/", "/expire", studio_api.sandbox_expire_lease),
                                               ("/v1/sandbox/jobs/", "/retry-now", studio_api.sandbox_retry_now)):
                    if route.startswith(prefix) and route.endswith(suffix) and len(route) > len(prefix + suffix):
                        found = action(resolved_cfg, unquote(route[len(prefix):-len(suffix)]))
                        if found is None:
                            self._send_json(404, {**version, "error": "unknown job"})
                        else:
                            self._send_json(200, studio_api.redact_tree({**version, **found}))
                        return
            except studio_api.SandboxRefused as exc:
                self._send_json(409, {**version, "error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {**version, "error": str(exc)})
                return
            self._send_json(404, {"error": "Not found"})

        # ------------------------------------------------------------------ AI provider manager (BYOK)
        def _handle_ai_get(self, route: str, qs: dict[str, list[str]]) -> None:
            """Provider overview, ai: section and model discovery. Token checked by the caller. No key values."""
            version = {"api_version": library_api.API_VERSION}
            try:
                if route == "/v1/ai/overview":
                    payload = provider_service.ai_overview(resolved_cfg, paths)
                elif route == "/v1/ai/config":
                    payload = provider_service.read_ai_config(paths)
                elif route.startswith("/v1/ai/providers/") and route.endswith("/models"):
                    if resolved_cfg.mock.enabled:
                        raise setup_service.SetupRefused("model discovery is off in mock mode: it makes no network calls")
                    name = unquote(route[len("/v1/ai/providers/"):-len("/models")])
                    refresh = (qs.get("refresh", ["0"])[0] or "0").lower() in ("1", "true", "yes")
                    payload = provider_service.provider_models(resolved_cfg, name, refresh=refresh)
                else:
                    self._send_json(404, {"error": "Not found"})
                    return
            except setup_service.SetupError as exc:
                self._send_json(exc.status, {**version, "error": redact_secrets(str(exc))})
                return
            except ConfigError as exc:
                self._send_json(400, {**version, "error": redact_secrets(str(exc))[:500]})
                return
            self._send_json(200, studio_api.redact_tree({**version, **payload}))

        def _handle_ai_post(self, route: str) -> None:
            """Connection tests need the token and a loopback Origin. Saving the ai: section or a credential also
            needs http.write_api and is refused in mock mode. Keys sent here are never echoed."""
            version = {"api_version": library_api.API_VERSION}
            writes = ("/v1/ai/config", "/v1/ai/credentials", "/v1/ai/credentials/remove")
            if route not in ("/v1/ai/test", *writes):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().rstrip("/") not in self._local_origins():
                self._send_json(403, {**version, "error": "AI provider routes accept only this server's own loopback origin"})
                return
            if route in writes and not self._write_allowed():
                return
            data = self._read_json_body()
            if data is None:
                return
            try:
                if route in writes and resolved_cfg.mock.enabled:
                    raise setup_service.SetupRefused("the Studio is running a mock sandbox; provider settings are read-only here")
                if route == "/v1/ai/test":
                    draft, key, model = data.get("provider"), data.get("api_key"), data.get("model")
                    result = provider_service.check_connection(
                        resolved_cfg, str(data.get("name") or ""), draft=draft if isinstance(draft, dict) else None,
                        api_key=key if isinstance(key, str) else None, model=model if isinstance(model, str) else None,
                        deep=bool(data.get("deep", False)))
                    self._send_json(200, studio_api.redact_tree({**version, **result}))
                    return
                if route == "/v1/ai/config":
                    expected = data.get("expected_sha256")
                    result = provider_service.save_ai_config(paths, data.get("ai"), dry_run=bool(data.get("dry_run", False)),
                                                             expected_sha256=expected if isinstance(expected, str) else None)
                    reload = result.pop("reload", None) if result.get("written") else None
                elif route == "/v1/ai/credentials":
                    result = provider_service.set_credential(paths, str(data.get("env") or ""), str(data.get("value") or ""))
                    # Config holds GROQ/GEMINI keys loaded at start; every other provider reads its key per call.
                    reload = {"config": True} if result["written"] and result["env"] in ("GROQ_API_KEY", "GEMINI_API_KEY") else None
                else:
                    result = provider_service.remove_credential(paths, str(data.get("env") or ""))
                    reload = {"config": True} if result["written"] and result["env"] in ("GROQ_API_KEY", "GEMINI_API_KEY") else None
                result.pop("reload", None)
            except setup_service.SetupInvalid as exc:
                self._send_json(400, {**version, "error": "invalid", "errors": exc.errors})
                return
            except setup_service.SetupConflict as exc:
                self._send_json(409, {**version, "error": str(exc), "reason": exc.reason, "current_sha256": exc.current_sha256})
                return
            except setup_service.SetupError as exc:
                self._send_json(exc.status, {**version, "error": redact_secrets(str(exc))})
                return
            except ConfigError as exc:
                self._send_json(400, {**version, "error": redact_secrets(str(exc))[:500]})
                return
            server = self.server
            reloading = bool(reload and getattr(server, "reloadable", False))
            result["reloading"] = reloading
            result["restart_required"] = bool(reload) and not reloading
            self._send_json(200, studio_api.redact_tree({**version, **result}))
            if reloading:
                server.reload_request = reload  # type: ignore[attr-defined]
                threading.Thread(target=server.shutdown, daemon=True).start()

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_security_headers(reject_bad_origin=True):
                return
            post_route = urlsplit(self.path).path
            if post_route.startswith("/v1/setup/"):
                self._handle_setup_post(post_route)
                return
            if post_route.startswith("/v1/config/"):
                self._handle_config(post_route, {}, "POST")
                return
            if setup_mode:
                self._setup_required()
                return
            if post_route.startswith("/v1/ai/"):
                self._handle_ai_post(post_route)
                return
            if post_route.startswith("/v1/"):
                self._handle_v1_write(post_route)
                return
            if self.path not in {"/ingest", "/process", "/reprocess", "/digest"}:
                self._send_json(404, {"error": "Not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return

            if self.path == "/ingest":
                data = self._read_json_body(allow_empty=False)
                if data is None:
                    return
                if not isinstance(data.get("url"), str):
                    self._send_json(400, {"error": "Missing string field 'url'"})
                    return
                res = enqueue(
                    url=data["url"],
                    source=str(data.get("source") or "http"),
                    vault=library,
                    force=bool(data.get("force", False)),
                )
                if res.get("result") == "invalid":
                    self._send_json(400, res)
                    return
                if bool(data.get("process", False)) and res.get("result") == "enqueued":
                    res = {**res, "process": process_queue(cfg=resolved_cfg, limit=1)}
                self._send_json(200, res)
                return

            if self.path == "/process":
                data = self._read_json_body(allow_empty=True)
                if data is None:
                    return
                ok, limit = self._parse_int(data.get("limit"), "limit", None)
                if not ok:
                    return
                res = process_queue(
                    cfg=resolved_cfg,
                    limit=limit,
                    dry_run=bool(data.get("dry_run", False)),
                    retry_failed=bool(data.get("retry_failed", False)),
                    re_extract=bool(data.get("force", False)),
                )
                self._send_json(200, res)
                return

            if self.path == "/reprocess":
                data = self._read_json_body(allow_empty=False)
                if data is None:
                    return
                sc = data.get("shortcode")
                all_items = bool(data.get("all", False))
                if not isinstance(sc, str) and not all_items:
                    self._send_json(400, {"error": "Provide 'shortcode' or set 'all': true"})
                    return
                res = reprocess(
                    cfg=resolved_cfg,
                    shortcodes=[sc] if isinstance(sc, str) and sc.strip() else None,
                    all_items=all_items,
                )
                self._send_json(200, res)
                return

            data = self._read_json_body(allow_empty=True)
            if data is None:
                return
            days = int(data.get("days", 7))
            tag = data.get("tag") if isinstance(data.get("tag"), str) else None
            dry_run = bool(data.get("dry_run", False))
            if not resolved_cfg.has_vault:
                self._send_json(409, {"error": _NO_VAULT_ERROR})
                return
            self._send_json(200, generate_digest(vault, days=days, tag=tag, dry_run=dry_run))

    studio_api.install_log_buffer()
    server = ReelsHTTPServer((host, port), _IngestHandler)
    server.setup_mode = setup_mode
    server.auth_token = resolved_token
    server.task_runner = task_runner
    if auto_generated:
        logger.debug("Generated ephemeral loopback auth token for reels-wiki HTTP server.")
    return server


def run_http_server(
    cfg: Config | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
) -> None:
    """Start the HTTP ingest server until interrupted."""
    server = make_http_server(cfg or load_config(), host=host, port=port, token=token)
    print(f"reels-wiki HTTP server listening on http://{host}:{port} (Ctrl+C to stop)", flush=True)
    print(f"Developer Studio: http://{host}:{port}/studio", flush=True)
    if token is None and not os.getenv("REELS_WIKI_HTTP_TOKEN") and server.auth_token:
        print(f"Session API token (set REELS_WIKI_HTTP_TOKEN for a fixed token): {server.auth_token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down HTTP server.", flush=True)
    finally:
        server.server_close()


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>reels-wiki Dashboard</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 960px; margin: 24px auto; padding: 0 16px; color: #111; }
  h1 { font-size: 20px; margin-bottom: 12px; }
  .bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 16px; }
  input, button { padding: 6px 10px; font-size: 14px; }
  button { cursor: pointer; }
  .stats { display: flex; gap: 16px; margin-bottom: 16px; font-size: 14px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px; border-bottom: 1px solid #ddd; vertical-align: top; }
  .err { color: #b91c1c; font-size: 12px; }
</style>
</head>
<body>
<h1>reels-wiki Local Dashboard</h1>
<p><a href="/studio">Open the Developer Studio</a> for queue, evidence and diagnostics views.</p>
<div class="bar">
  <input id="tok" type="password" placeholder="API token (if set)">
  <button onclick="load()">Refresh</button>
  <button onclick="processQueue()">Process Queue</button>
  <span id="msg"></span>
</div>
<div class="stats" id="stats"></div>
<table>
  <thead><tr><th>Shortcode / URL</th><th>Status</th><th>Stage (yt-dlp / Whisper / Vision)</th><th>Error</th><th>Action</th></tr></thead>
  <tbody id="rows"></tbody>
</table>
<script>
const headers = () => {
  const t = document.getElementById('tok').value.trim();
  return t ? { 'Authorization': 'Bearer ' + t, 'Content-Type': 'application/json' } : { 'Content-Type': 'application/json' };
};
const stageOf = (it) => {
  if (it.status === 'processed') return 'yt-dlp + Whisper + Vision (done)';
  if (it.status === 'failed') return it.last_error ? 'Failed: ' + it.last_error.slice(0, 60) : 'Failed';
  return 'Queued (yt-dlp -> Whisper -> Vision)';
};
const esc = (s) => String(s || '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function load() {
  const h = headers();
  const [sRes, qRes] = await Promise.all([fetch('/stats', { headers: h }), fetch('/queue?limit=50', { headers: h })]);
  if (!sRes.ok || !qRes.ok) { document.getElementById('msg').textContent = 'Auth required or server error'; return; }
  const s = await sRes.json();
  const q = await qRes.json();
  document.getElementById('stats').textContent = `Pending: ${s.pending || 0} | Processed: ${s.processed || 0} | Failed: ${s.failed || 0}`;
  const tb = document.getElementById('rows');
  tb.innerHTML = '';
  for (const it of q.items || []) {
    if (it.status === 'processed') continue;
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><a href="${esc(it.url)}" target="_blank" rel="noreferrer">${esc(it.shortcode || it.url)}</a></td>`
      + `<td>${esc(it.status)}</td><td>${esc(stageOf(it))}</td><td class="err">${esc(it.error || it.last_error || '')}</td>`
      + `<td><button onclick="reprocess('${esc(it.shortcode)}')">Reprocess</button></td>`;
    tb.appendChild(tr);
  }
}
async function reprocess(shortcode) {
  document.getElementById('msg').textContent = 'Reprocessing...';
  const r = await fetch('/reprocess', { method: 'POST', headers: headers(), body: JSON.stringify({ shortcode }) });
  document.getElementById('msg').textContent = r.ok ? 'Reprocessed' : 'Reprocess failed';
  load();
}
async function processQueue() {
  document.getElementById('msg').textContent = 'Processing...';
  const r = await fetch('/process', { method: 'POST', headers: headers(), body: JSON.stringify({ limit: 10 }) });
  document.getElementById('msg').textContent = r.ok ? 'Done' : 'Process failed';
  load();
}
load();
</script>
</body>
</html>
"""
