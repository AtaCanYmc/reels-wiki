"""Small filesystem/text helpers shared across modules."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unicodedata
from pathlib import Path

_TR_MAP = str.maketrans(
    {
        "ç": "c", "Ç": "c", "ğ": "g", "Ğ": "g", "ı": "i", "İ": "i", "I": "i",
        "ö": "o", "Ö": "o", "ş": "s", "Ş": "s", "ü": "u", "Ü": "u",
    }
)


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + fsync + os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def slugify(text: str, max_len: int = 80) -> str:
    """ASCII kebab-case slug; transliterates Turkish characters."""
    text = (text or "").translate(_TR_MAP)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > max_len:
        cut = text[:max_len]
        text = (cut.rsplit("-", 1)[0] if "-" in cut else cut).strip("-")
    return text


def normalize_key(text: str) -> str:
    """Lowercase alphanumerics only (emoji/punctuation/spaces dropped) for fuzzy heading matches."""
    return slugify(text, max_len=200).replace("-", "")


def one_line(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


_SECRET_PATTERNS = (
    re.compile(r"\bgsk_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(r"(?i)(\b(?:api[_-]?key|token|secret|password)\s*[:=]\s*)([^\s,;\"']+)"),
)
_SECRET_ENV_VARS = ("GROQ_API_KEY", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "REELS_WIKI_HTTP_TOKEN")
# A setting or environment variable whose name ends like this holds a credential: OPENROUTER_API_KEY, groq_api_key,
# TELEGRAM_BOT_TOKEN, DB_PASSWORD. ``api_key_env`` (which names a variable) and ``max_tokens`` do not match.
_SECRET_NAME_RE = re.compile(
    r"(?:^|_)(?:api_?key|key|token|secret|client_secret|password|passwd|private_key|access_key|credentials?)$", re.IGNORECASE)
# Not secrets by name, but private enough that the Studio masks them like one.
SENSITIVE_NAMES = frozenset({"TELEGRAM_ALLOWED_CHAT_ID", "telegram_allowed_chat_id"})
# Values of discovered (not listed) secret variables shorter than this are not redacted, so a stand-in such as
# OLLAMA_API_KEY=ollama does not erase the word "ollama" from every log line.
_MIN_DISCOVERED_SECRET_LEN = 12


def is_secret_name(name: str) -> bool:
    """True when a config key or environment variable name says it holds a credential."""
    return bool(name) and (name in SENSITIVE_NAMES or bool(_SECRET_NAME_RE.search(name.strip())))


def _discovered_env_secrets() -> list[str]:
    out = []
    for var, val in os.environ.items():
        if var in _SECRET_ENV_VARS or not _SECRET_NAME_RE.search(var):
            continue
        val = val.strip()
        if len(val) >= _MIN_DISCOVERED_SECRET_LEN:
            out.append(val)
    return out


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Mask API keys, bearer tokens, and configured env secrets in logs or HTTP error strings."""
    if not text:
        return text
    out = _SECRET_PATTERNS[0].sub("[REDACTED_GROQ_KEY]", text)
    out = _SECRET_PATTERNS[1].sub("[REDACTED_GEMINI_KEY]", out)
    out = _SECRET_PATTERNS[2].sub("Bearer [REDACTED]", out)
    out = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]", out)

    literals: list[str] = []
    for var in _SECRET_ENV_VARS:
        val = os.getenv(var, "").strip()
        if len(val) >= 6:
            literals.append(val)
    literals += _discovered_env_secrets()
    for secret in extra_secrets or []:
        if secret and len(secret) >= 6:
            literals.append(secret)
    # Longest first, so a secret that contains another is replaced whole.
    for lit in sorted(set(literals), key=len, reverse=True):
        out = out.replace(lit, "[REDACTED]")
    return out


def lease_token_fingerprint(token: str | None) -> str | None:
    """Short, non-reversible label for a fencing token, safe to show in a UI or a log."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8] if token else None
