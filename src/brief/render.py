"""Write a standalone, escaped brief with keyboard-accessible evidence."""

import html
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from src.guardrails import CLAIM_MARKER, EVENT_MARKER, HEADER_TEXT
from src.provenance import lookup_claim
from src.security import redact_secrets

AUDIT_KEYS = (
    "run_id",
    "as_of",
    "mode",
    "status",
    "quiet_day",
    "events",
    "event_status",
    "matches",
    "predictions",
    "assessments",
    "provenance",
    "brief",
    "review",
    "review_iterations",
    "hitl",
    "route_history",
    "handoffs",
    "node_log",
    "errors",
    "token_log",
    "revision",
)
_INLINE = re.compile(f"(?:{CLAIM_MARKER.pattern})|(?:{EVENT_MARKER.pattern})")
_STYLE = """
body { font: 1rem/1.55 system-ui, sans-serif; color: #182b37; background: #f7f8f7; margin: 0; }
main { max-width: 49rem; margin: auto; padding: 2rem 1.2rem; }
h1, h2 { line-height: 1.22; }
blockquote { border-left: .2rem solid #687f89; margin: .5rem 0; padding-left: 1rem; }
a { color: #135772; text-underline-offset: .14em; overflow-wrap: anywhere; }
a:focus-visible { outline: .16rem solid #124365; outline-offset: .2em; }
.evidence { display: none; padding: 1rem; margin-block: 1rem; border: 1px solid #687f89; background: white; }
.evidence:target { display: block; position: fixed; right: 1rem; bottom: 1rem;
  width: min(30rem, calc(100% - 4rem)); max-height: 70vh; overflow: auto; box-shadow: 0 .3rem 1.3rem #182b3740; }
dd { margin-left: 0; overflow-wrap: anywhere; }
dt { font-weight: 650; }
"""


def output_dir(run_id: str, as_of: str) -> Path:
    """Return the absolute daily output folder without allowing a run ID or date to escape it."""
    for part in (run_id, as_of):
        if not re.fullmatch(r"[\w.:-]+", part) or part in {".", ".."}:
            raise ValueError("Invalid run ID or replay date")
    root = Path(os.environ.get("RISKRADAR_OUTPUT_DIR") or "outputs").absolute()
    return root / run_id / as_of


def _source_url(value: str | None) -> str | None:
    if not value or any(ch.isspace() or ch in '<>"' for ch in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username else None


def _urls(event: dict, quote: str) -> list[str]:
    return list(
        dict.fromkeys(
            url
            for cite in event.get("citations", [])
            if quote in (cite.get("quote") or event.get("title") or "") and (url := _source_url(cite.get("url")))
        )
    )


def _inline(line: str, state: dict, claims: dict) -> str:
    parts, start = [], 0
    for match in _INLINE.finditer(line):
        parts.append(html.escape(line[start : match.start()]))
        shown, cid, quote, eid = match.groups()
        if cid:
            rec = lookup_claim(state, cid)
            if rec:
                claims[cid] = rec
                parts.append(f'<a href="#claim-{html.escape(cid)}">{html.escape(shown)}</a>')
            else:
                parts.append(html.escape(shown))
        else:
            event = (state.get("events") or {}).get(eid) or {}
            sources = " ".join(f'<a href="{html.escape(url)}">Source</a>' for url in _urls(event, quote))
            parts.append(f'"{html.escape(quote)}" {sources}'.rstrip())
        start = match.end()
    parts.append(html.escape(line[start:]))
    return "".join(parts)


def _evidence(cid: str, rec: dict) -> str:
    def entry(label: str, value: object) -> str:
        return f"<dt>{label}</dt><dd>{html.escape(str(value))}</dd>"

    sources = []
    for src in rec.get("sources") or []:
        name = html.escape(str(src.get("ref_id") or src.get("kind")))
        url = _source_url(src.get("url"))
        sources.append(f'<a href="{html.escape(url)}">{name}</a>' if url else name)
    fields = [
        entry("Value", rec.get("value")),
        entry("Formula", rec.get("formula")),
        entry("Inputs", json.dumps(rec.get("inputs") or {}, ensure_ascii=False)),
        entry("Computed by", rec.get("computed_by")),
        entry("As of", rec.get("as_of")),
        f"<dt>Sources</dt><dd>{', '.join(sources) or 'No linked source'}</dd>",
    ]
    return (
        f'<section class="evidence" id="claim-{html.escape(cid)}" tabindex="-1" aria-label="Claim evidence">'
        f'<h2>Claim evidence</h2><dl>{"".join(fields)}</dl><a href="#brief">Return to brief</a></section>'
    )


def _html(markdown: str, state: dict) -> str:
    claims, body = {}, []
    tags = (("# ", "h1"), ("## ", "h2"), ("> ", "blockquote"))
    in_list = False
    for line in markdown.splitlines():
        bullet = line.startswith("- ")
        if in_list != bullet:
            body.append("<ul>" if bullet else "</ul>")
            in_list = bullet
        if not line:
            continue
        tag, value = ("li", line[2:]) if bullet else ("p", line)
        for prefix, name in tags:
            if line.startswith(prefix):
                tag, value = name, line[len(prefix) :]
                break
        body.append(f"<{tag}>{_inline(value, state, claims)}</{tag}>")
    if in_list:
        body.append("</ul>")
    body.extend(_evidence(cid, rec) for cid, rec in claims.items())
    day = html.escape(state["as_of"])
    return (
        '<!doctype html>\n<html lang="en"><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width, initial-scale=1"><title>Risk brief {day}</title><style>{_STYLE}</style>'
        f'<main id="brief" tabindex="-1">{"".join(body)}</main></html>\n'
    )


def _withheld(state: dict) -> str:
    headline = f"# Risk brief {state['as_of']}"
    header = "\n".join(f"> {line}" for line in HEADER_TEXT)
    for hit in state.get("hitl") or []:
        if (hit.get("resolution") or {}).get("decision") == "stop":
            why = f"An analyst stopped publication at {hit['condition']} ({hit['event_id']})."
            return f"{headline}\n\n{header}\n\nResults withheld. {why}\n"
    return f"{headline}\n\n{header}\n\nResults withheld. The run escalated. See the audit for details.\n"


def _markdown_citations(markdown: str, state: dict) -> str:
    def add_source(match: re.Match) -> str:
        quote, eid = match.groups()
        event = (state.get("events") or {}).get(eid) or {}
        links = " ".join(f"[Source](<{url}>)" for url in _urls(event, quote))
        literal = re.sub(r"([\\\[\]*_`])", r"\\\1", html.escape(quote, quote=False))
        return f'"{literal}" [[{eid}]] {links}'.rstrip()

    chunks, prior = [], 0
    for match in EVENT_MARKER.finditer(markdown):
        chunks.append(html.escape(markdown[prior : match.start()], quote=False))
        chunks.append(add_source(match))
        prior = match.end()
    chunks.append(html.escape(markdown[prior:], quote=False))
    result = "".join(chunks)
    for line in HEADER_TEXT:
        result = result.replace(f"&gt; {line}", f"> {line}", 1)
    return result


def render_outputs(state: dict) -> dict:
    """Write the marker Markdown, standalone HTML and JSON audit for one finished day."""
    folder = output_dir(state["run_id"], state["as_of"])
    folder.mkdir(parents=True, exist_ok=True)
    draft = (state.get("brief") or {}).get("markdown") or ""
    if any(line not in draft for line in HEADER_TEXT):
        draft = "\n".join(f"> {line}" for line in HEADER_TEXT) + f"\n\n{draft}"
    markdown = _withheld(state) if state.get("status") == "escalated" else draft
    paths = {"brief_md": folder / "brief.md", "brief_html": folder / "brief.html", "audit": folder / "audit.json"}
    audit = {key: state.get(key) for key in AUDIT_KEYS}
    audit["prompt_versions"] = sorted(
        {
            f"{r['prompt_name']}@{r['prompt_version']}"
            for r in state.get("token_log") or []
            if r.get("prompt_name") and r.get("prompt_version")
        }
    )
    audit["model_ids"] = sorted({r["model"] for r in state.get("token_log") or [] if r.get("model")})
    files = {
        "brief_md": _markdown_citations(markdown, state),
        "brief_html": _html(markdown, state),
        "audit": redact_secrets(json.dumps(audit, indent=2, ensure_ascii=False)) + "\n",
    }
    for name, path in paths.items():
        path.write_text(files[name], encoding="utf-8")
    return {key: str(path) for key, path in paths.items()}
