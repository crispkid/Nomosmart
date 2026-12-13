"""Most text one document may carry (CHG-586 TEXTLIMIT586-001, TEXTEDIT586-001).

CHG-584 measured worker memory growing with the amount of text (about 195 MiB per MiB of English at
station 4), and whole-document tagging sends the full text to the Tagging model at once. The limit is
counted in product tokens so English and Chinese documents are treated alike.
"""
from __future__ import annotations

from app.core.errors import AppError
from app.domain.tokenization import UnicodeTokenCounter


def require_text_within_limit(text: str, settings) -> int:
    """Return the token count of `text`; raise `document_text_too_large` when it is over the configured limit."""
    tokens = UnicodeTokenCounter().count(text)
    limit = settings.document_max_text_tokens
    if tokens > limit:
        raise AppError("document_text_too_large", "The document has more text than the configured limit; split it into smaller documents",
                       status_code=413, details={"text_tokens": tokens, "max_text_tokens": limit})
    return tokens
