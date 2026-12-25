"""Plain text for a local copy button, from already verified source selections."""
from __future__ import annotations

from docx_reader import citation_anchor
from pdf_reader import PdfCitation


def _place(hit) -> str:
    citation = hit.citation
    suffix = "（PDF 文件页序）" if isinstance(citation, PdfCitation) else ""
    return f"{hit.item.name} · {citation_anchor(citation)}{suffix}"


def quote(hit) -> str:
    """Can only be used after the caller has located this exact citation."""
    return f"{hit.citation.excerpt}\n出处：{_place(hit)}"


def steps_from_verified_turn(turn) -> str:
    """Only a complete card from a single verified source; never treat raw fragments as steps."""
    card = turn.card
    hits = turn.hits
    if card is None or len(hits) != card.count or not 2 <= card.count <= 10:
        return ""
    owner = hits[0].item
    traced = hits[0].turn
    if (turn.scope != owner.ident or len(traced.citations) != card.count
            or any(hit.item != owner or hit.turn is not traced or hit.offset != i or hit.step != i + 1
                   or hit.feature is not None for i,hit in enumerate(hits))):
        return ""
    body = [f"{card.title}（型号 {card.model}） · 操作步骤原文"]
    body.extend(f"第 {hit.step} 步\n{quote(hit)}" for hit in hits)
    return "\n\n".join(body)
