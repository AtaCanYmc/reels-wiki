"""Text normalization shared by deterministic ids and (later) search indexing.

``normalize_for_id`` must stay stable: changing it changes every content-derived id. Bump
``ID_NORMALIZATION_VERSION`` and plan a migration if it ever has to change.
"""
from __future__ import annotations

import re
import unicodedata

ID_NORMALIZATION_VERSION = 1
_WS = re.compile(r"\s+")
_OUTER_PUNCT = " \t\n\r.,;:!?\"'`()[]{}<>«»“”‘’…-–—"


def normalize_for_id(text: str) -> str:
    """NFKC, Turkish-safe casefold (İ and ı fold to i), whitespace collapsed, outer punctuation stripped."""
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("İ", "i").casefold().replace("ı", "i")
    s = unicodedata.normalize("NFC", s.replace("i\u0307", "i"))
    s = _WS.sub(" ", s)
    return s.strip(_OUTER_PUNCT)
