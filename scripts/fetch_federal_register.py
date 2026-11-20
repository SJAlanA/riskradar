"""Fetch Federal Register documents about trade measures into ``data/archive/federal_register/fr.jsonl``.

Owner: Parth. Free API, no key. Stores title, abstract, url, agencies, document type, publication date
and the stated effective date (``effective_on``) for documents that mention tariffs, Section 232/301,
antidumping, export controls or the Entity List.

    python scripts/fetch_federal_register.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dry-run]
"""

import time

from _fetch_common import get, merge_jsonl, session, window_args, write_jsonl

API = "https://www.federalregister.gov/api/v1/documents.json"
REL = "federal_register/fr.jsonl"
TERMS = ("tariff", '"section 232"', '"section 301"', "antidumping", '"export controls"', '"entity list"')
FIELDS = ("document_number", "title", "abstract", "html_url", "agencies", "type", "publication_date", "effective_on")


def _row(doc: dict, term: str) -> dict:
    row = {
        "item_id": f"FR-{doc['document_number']}",
        "published_at": doc["publication_date"],
        "title": (doc.get("title") or "").strip()[:1000],  # metadata only: some notices have 1,000+ char titles
        "abstract": (doc.get("abstract") or "").strip()[:4000],
        "url": doc.get("html_url"),
        "agencies": sorted({a.get("name") or a.get("raw_name") or "" for a in doc.get("agencies") or []} - {""}),
        "doc_type": doc.get("type"),
        "query": term,
    }
    if doc.get("effective_on"):
        row["effective_date"] = doc["effective_on"]
    return row


def main() -> None:
    args = window_args(__doc__.splitlines()[0], pre_days=35)
    s = session()
    found: list[dict] = []
    for term in TERMS:
        page = 1
        while True:
            params = [("conditions[term]", term), ("conditions[publication_date][gte]", args.start),
                      ("conditions[publication_date][lte]", args.end), ("per_page", 100), ("page", page),
                      ("order", "oldest")] + [("fields[]", f) for f in FIELDS]  # fmt: skip
            data = get(s, API, params=params)
            results = data.get("results") or []
            found += [_row(doc, term) for doc in results]
            print(f"{term} page {page}: {len(results)}")
            if page >= int(data.get("total_pages") or 1):
                break
            page += 1
            time.sleep(1)
    rows = merge_jsonl(REL, found)
    print(f"{len(found)} fetched, {len(rows)} unique documents")
    if not args.dry_run:
        write_jsonl(REL, rows, API, window={"start": args.start, "end": args.end}, terms=list(TERMS))


if __name__ == "__main__":
    main()
