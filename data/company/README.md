# Company data (fictional)

**Cayuga Precision Components** is a fictional manufacturer in Rochester, NY, that makes industrial pumps and motor assemblies. Annual revenue: **$48,000,000**. It does not exist. Every supplier name here is invented, and any resemblance to a real company is accidental. The news, weather and sanctions archive the system replays is real; this company and its suppliers are not.

## `suppliers.json`

20 suppliers, one per purchased part. Fields:

| Field | Meaning |
| --- | --- |
| `supplier_id` | `S01`..`S20`, used everywhere as the key |
| `name` | fictional legal name (legal suffixes kept so sanctions-name normalisation has something to strip) |
| `city`, `lat`, `lon` | the real city and its real coordinates (used for weather) |
| `country` | ISO-2 **country of origin**: where the part is made. Event matching always uses this field |
| `hq_country` | ISO-2 country of the supplier's head office. **Never used for matching** |
| `port` | the real port (or land crossing / airport) the part ships from, for logistics events |
| `part`, `hs_code` | what we buy and its 6-digit HS code |
| `annual_spend_usd` | what we pay the supplier per year (total $27.31M, about 57% of revenue) |
| `revenue_dependency_usd` | annual revenue that cannot ship without this part. Products need many parts, so these sum to far more than revenue ($357M) |
| `single_source` | no qualified second source (+5 on the risk score) |
| `lead_time_days`, `daily_usage_units`, `safety_stock_days` | planning parameters for the synthetic inventory generator |

### Origin traps

Three suppliers have a head office in a different country from where the part is made. Golden match cases test that an event about the HQ country does **not** match them:

| Supplier | Made in (`country`) | HQ (`hq_country`) |
| --- | --- | --- |
| S06 Jadepeak Microsystems (microcontrollers) | TW | US |
| S12 Straits Sensortechnik (pressure sensors) | MY | DE |
| S16 Bajio Machined Metals (machined aluminum) | MX | US |

### Single-source suppliers

S01 (PCBs), S04 (mechanical seals), S06 (microcontrollers), S12 (pressure sensors), S15 (rare-earth magnets).

## `config.json`

Every threshold, weight and limit the agents use: risk tiers and weights, horizons, expected delay per event category, HITL thresholds, loop and review limits, per-purpose LLM settings, and dated model prices. Nobody hardcodes these numbers. Read them with `src.provenance.load_config()`. The meaning of each key is in `docs/DESIGN.md`.
