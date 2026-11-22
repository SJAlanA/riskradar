"""Turn brief or answer text into safe HTML where every claim marker opens its provenance inline.

The text is escaped first; only the markup this module writes is trusted. Supports the small markdown
subset Briefing and Q&A write: ``#``/``##`` headings, ``- `` list items and paragraphs.
"""

from __future__ import annotations

import re

from markupsafe import Markup, escape

from src.guardrails import CLAIM_MARKER, EVENT_MARKER
from src.provenance import lookup_claim

_MARKERS = re.compile(f"(?:{CLAIM_MARKER.pattern})|(?:{EVENT_MARKER.pattern})")


def _claim(state: dict, shown: str, claim_id: str) -> str:
    rec = lookup_claim(state, claim_id)
    if rec is None:
        return f'<span class="num missing" title="no provenance record">{escape(shown)}</span>'
    sources = "".join(
        f"<li><span class='mono'>{escape(s.get('kind'))}</span> {escape(s.get('ref_id'))}"
        f"{' · ' + str(escape(s.get('published_at'))) if s.get('published_at') else ''}</li>"
        for s in rec.get("sources") or []
    )
    return (
        f'<details class="prov"><summary class="num">{escape(shown)}</summary><div class="prov-body">'
        f'<p class="mono">{escape(rec.get("formula"))}</p><dl><dt>Claim</dt><dd class="mono">{escape(claim_id)}</dd>'
        f'<dt>Tool</dt><dd class="mono">{escape(rec.get("tool"))}</dd><dt>By</dt><dd>{escape(rec.get("computed_by"))}'
        f"</dd></dl><ul class='sources'>{sources}</ul></div></details>"
    )


def _event(state: dict, quote: str, event_id: str) -> str:
    event = (state.get("events") or {}).get(event_id) or {}
    url = next((c.get("url") for c in event.get("citations") or [] if c.get("url")), None)
    text = f"&ldquo;{escape(quote)}&rdquo;"
    if url and url.startswith(("http://", "https://")):
        text = f'<a href="{escape(url)}" rel="noopener noreferrer">{text}</a>'
    return f'<q class="evt">{text} <span class="mono id">{escape(event_id)}</span></q>'


def inline(text: str, state: dict) -> str:
    """One line: escape everything except the markers, which become provenance and citation markup."""
    out, pos = [], 0
    for m in _MARKERS.finditer(text):
        out.append(str(escape(text[pos : m.start()])))
        if m.group(1) is not None:
            out.append(_claim(state, m.group(1), m.group(2)))
        else:
            out.append(_event(state, m.group(3), m.group(4)))
        pos = m.end()
    out.append(str(escape(text[pos:])))
    return "".join(out)


def render(text: str, state: dict) -> Markup:
    html, items = [], []

    def flush() -> None:
        if items:
            html.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()

    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            items.append(inline(stripped[2:], state))
            continue
        flush()
        if stripped.startswith("## "):
            html.append(f"<h3>{inline(stripped[3:], state)}</h3>")
        elif stripped.startswith("# "):
            html.append(f"<h2>{inline(stripped[2:], state)}</h2>")
        elif stripped:
            html.append(f"<p>{inline(stripped, state)}</p>")
    flush()
    return Markup("".join(html))
