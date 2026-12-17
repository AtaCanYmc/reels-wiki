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


SEARCH_NORMALIZATION_VERSION = 1
_WORD = re.compile(r"\w+", re.UNICODE)


def normalize_search(text: str) -> str:
    """Search normalization (decision D7), applied to indexed text and to queries, never to displayed text.

    NFKC, casefold with Turkish dotted and dotless i folded to ``i``, then combining marks removed, so
    ``şçğöü`` matches ``scgou`` and ``KIRMIZI`` matches ``kırmızı``. Rare Turkish minimal pairs such as
    ``kır``/``kir`` merge; that is the accepted trade-off. Bump ``SEARCH_NORMALIZATION_VERSION`` on any
    change: the library rebuilds its search index when the stored version differs.
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("İ", "i").casefold().replace("ı", "i")
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if not unicodedata.combining(ch))
    return _WS.sub(" ", unicodedata.normalize("NFC", s)).strip()


def search_tokens(text: str) -> list[str]:
    """Normalized word tokens, in order, without duplicates."""
    out: list[str] = []
    for tok in _WORD.findall(normalize_search(text)):
        if tok not in out:
            out.append(tok)
    return out
