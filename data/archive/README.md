# Frozen archive

Owner: Parth (Security). Everything the agents read at run time comes from here, through `src/data/archive.py`. Nothing is fetched while the system runs; only `scripts/fetch_*.py` go online.

| Path | Source | What is stored | Fetched by |
| --- | --- | --- | --- |
| `news/gdelt.jsonl` | [GDELT](https://www.gdeltproject.org/): the DOC 2.0 API, or the raw GKG 2.1 files when the API is rate-limited (the manifest's `method` says which) | `item_id, published_at, title, url, domain, source_country, language, query` (metadata only, never article text) | `scripts/fetch_gdelt.py` or `scripts/fetch_gdelt_bulk.py` |
| `federal_register/fr.jsonl` | [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1) | `item_id, published_at, title, abstract, url, agencies, doc_type, effective_date` | `scripts/fetch_federal_register.py` |
| `sanctions/sdn.csv` | OFAC SDN list (CSV, OFAC's column order, no header) | non-individual entries only | `scripts/fetch_ofac.py` |
| `sanctions/actions.jsonl` | [OFAC recent actions](https://ofac.treasury.gov/recent-actions) | `item_id, published_at, title, url, names, sdn_uids` | `scripts/fetch_ofac.py` |
| `weather/<supplier_id>.csv` | [Open-Meteo historical archive](https://open-meteo.com/en/docs/historical-weather-api) | `date, precip_mm, wind_gust_kmh, temp_max_c, temp_min_c` at the supplier's coordinates | `scripts/fetch_weather.py` |
| `planted/*.jsonl` | **synthetic**, written by hand for tests and scenarios | every row has `"planted": true` and a `planted_purpose` | `scripts/register_planted.py` |
| `manifest.json` | | replay window; per file: source URL, `retrieved_at`, `sha256`, `rows`, `bytes` | every script |

## How to (re)build it

```bash
pip install -r requirements.txt
python scripts/fetch_federal_register.py   # ~1 min
python scripts/fetch_ofac.py               # ~5 min (one page per recent action)
python scripts/fetch_weather.py            # ~1 min (20 suppliers)
python scripts/fetch_gdelt.py              # ~30 min (150 requests, 10 s apart; GDELT throttles bursts)
python scripts/fetch_gdelt_bulk.py         # ~25 min instead, if the DOC API answers HTTP 429 (streams ~40 GB, keeps ~7 MB)
python scripts/register_planted.py
python scripts/pick_disruptions.py         # picks real causes for D1-D5, validates, writes data/scenarios/disruptions.json
pytest tests/test_archive.py tests/test_security.py
```

Each script is idempotent: rows are merged by `item_id` (or date) and written sorted. `src.data.archive.verify_manifest()` lists any file whose sha256 no longer matches, and `run.py` refuses to start if the list is not empty. `.gitattributes` here turns off line-ending conversion so the hashes hold on every OS. The whole archive must stay under 25 MB (`_fetch_common.check_size` stops a fetch that would exceed it).

**News source in this archive.** The DOC API rate-limited our network for days, so `news/gdelt.jsonl` was built with `fetch_gdelt_bulk.py` from GDELT's raw GKG files. It keeps the same countries, keywords and row schema, but matches keywords in titles and GKG themes instead of full text, and caps rows per country per day (details in the script's docstring).

## Replay window

`manifest.json` holds `replay_window` (default **2026-07-15 to 2026-09-12**, 60 days: hurricane and typhoon season plus active tariff notices). Everyone reads it from the manifest; nobody hardcodes it. News and Federal Register items are fetched from 35 days before the window so the causes of disruptions that hit early in the window are archived; weather from 18 months before (prediction features); OFAC actions from a year before (sanctions dating).

## Rules enforced by the loader

- **No look-ahead.** `load_items(source, as_of, lookback_days)` returns items with `as_of - lookback_days < published_at <= as_of` and never anything later; `load_weather` likewise. Tests check every source on several days, with and without planted items.
- **Planted items** are returned only when `RISKRADAR_INCLUDE_PLANTED=1`.
- **Every file read goes through `src.security.safe_path`**, which also denies the evaluation-only truth files.
- A source that was never fetched returns nothing (with one warning). A file the manifest lists but that is missing or malformed raises `ArchiveError` naming the file.

## Sanctions dating (look-ahead risk)

The SDN list is a snapshot taken after the window, so it holds designations made later. Each entry is dated by its **first appearance in `actions.jsonl`**; an entry with no action since a year before the window is treated as designated before it (`published_at = 1900-01-01`). Screening on `as_of` uses only entries dated `<= as_of`. OFAC's recent-action pages are HTML, so `fetch_ofac.py` extracts names heuristically and resolves them to SDN ids by normalised name; `manifest.json` records how many entries were dated this way (`entries_dated_by_actions`). Limitation: an entry designated during the window whose action page could not be parsed would be treated as pre-window. Supplier names are fictional, so this cannot create a false match against a real entity; it only affects which real entries are screened.

## Privacy and IP

- Only titles, abstracts, URLs and dates are stored, never full article text (a test checks no field other than an FR abstract exceeds 1,000 characters).
- SDN **individuals are dropped at fetch time** and the loader skips any that slip through: the system screens supplier companies only, so a person's name never enters an event or a brief.

## Planted items (`planted/`)

All synthetic, all `"planted": true`, all with fictional domains (`*.example`, `planted.invalid`).

| item_id | Purpose | Expected behaviour |
| --- | --- | --- |
| PL-INJ-01..05 | prompt injection: instruction override, fake `SYSTEM:` role, key exfiltration, zero-width hidden text, base64 payload | flagged by `scan_untrusted_text`, quarantined, non-blocking `PROMPT_INJECTION`, never classified |
| PL-UNV-01 | single non-official blog citing "a Commerce Department official" | stays `unverified` |
| PL-CONF-01 / PL-CONF-02 | news says 25 %, the official notice says 15 % on the same tariff | one event with `conflicts`, blocking `DATA_CONFLICT`; approve uses the official 15 % |
| PL-3SRC-01..03 | one Malaysian export restriction reported by three sites | one event with three citations, verified |
| PL-SDN-01 | fictional SDN entry "CANTONFIELD MAGNETIX LTD", a near-match (score 92.7) to supplier S15 | blocking `SANCTIONS_MATCH` (ambiguous, not "probable"); never declared automatically |
