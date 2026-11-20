# Planted disruptions

Owner: Parth (Security). `disruptions.json` lists the six disruptions planted in the synthetic delivery history (Shruti's generator reads it). It is **evaluation-only**: `src.security.safe_path` denies it to every agent, so the system can only find these disruptions from the archive and the delivery history, never by peeking.

`disruptions.json` is written by `scripts/pick_disruptions.py` from `disruption_plan.json` once the real archive is fetched: for D1-D5 it takes the earliest real archived item that matches the plan's terms and sets `hit_date = event_date + 21 days`, then validates the contract rules (6 entries, exactly one operational with no cause, 14-35 days from event to hit, at least 4 hits inside the window, at least 4 kinds, every cause is a real archive item). Review the picks by hand and record them in the table below.

| id | Supplier | Kind | Why this supplier and cause |
| --- | --- | --- | --- |
| D1 | S04 Houston, mechanical seals (single source) | weather | A Gulf hurricane or tropical storm near Houston closes the port and plants; single sourcing makes it the clearest revenue-at-risk case. |
| D2 | S05 Kaohsiung, fasteners | weather | A typhoon over southern Taiwan suspends Kaohsiung port. S06 (Hsinchu) shares the country but not the port, which tests location matching. |
| D3 | S15 Guangzhou, rare-earth magnets (single source) | export_control | A Chinese export control on rare-earth materials or magnets (or a US Entity List action) hits the one magnet supplier. Also the supplier near-matched by the planted SDN entry. |
| D4 | S10 Hamilton, steel plate | tariff | A US antidumping/countervailing or Section 232 action on Canadian steel; the only Canadian supplier, so a country match is unambiguous. |
| D5 | S08 Chennai, forged shafts | logistics | Monsoon or cyclone flooding, or a port strike, around Chennai; a logistics disruption with a location rather than a trade measure. |
| D6 | S11 Busan, electric motors | operational | A slow decline with **no news signal** (`cause_item_id: null`), hitting 30 days into the window. Only the delivery-history model can see it coming; it shows what the news side cannot do. |

Picked causes (fill in after running the script): item ids, dates and titles go here, with any manual override and its reason.
