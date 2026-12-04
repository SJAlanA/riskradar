# Dashboard design notes

Owner: Ishitha. Revised by Alan (Nov 22) after the first build read as generated: the team's design rules (the taste rules of `scroll-craft`), applied to a working tool rather than a marketing page.

**Feel.** An operations product a supply-risk analyst keeps open all day: an app shell with a sidebar, hairline-divided tables, dense type. It should look like software a company buys, not a demo page. No hero numbers, no card grids, no gradients, no glow.

**Structure.**
- **Overview** (home, `/`): three things in order, nothing else. A three-cell strip (cases waiting on a decision with how many block a day; suppliers at elevated or above with the tier bar and counts; single-source suppliers flagged), then **Needs a decision** with each open issue once (the same blocking condition on the same subject across ten days is one row with its date range; non-blocking cases such as prompt injections fold into one line), then the eight highest-scoring suppliers. The day's matched events and the per-day status live on the day view and Runs page, linked from the footer, not repeated here. Revised Dec 2 after the overview read as too dense: it had five stat cells, a separate tier-mix panel, a recent-days table and a 159-row events table competing with the two things an analyst acts on. The default run is the one with the most scored days, so a one-day scenario run never hides the replay.
- **Review queue** (`/queue`): list and detail. Cases on the left (blocking first), the selected case on the right with its evidence open and the decision form underneath. `?case=H-...` selects a case; links from the overview and supplier pages use it.
- **Suppliers, Runs, Ask, day view**: same shell, tables in one bordered surface, long logs in a scroll box with a sticky header.

**The one thing a template dashboard does not do.** Every number opens its provenance chain inline. A score, a dollar figure or a probability is a disclosure (`<details>`): open it and you see the formula, the tool that computed it, its exact inputs and the dated sources, without leaving the row.

**Palette (six roles, light and dark).** Cool neutral canvas, white surfaces, a slightly darker sidebar, ink near-black, tinted slate for secondary text, and one cobalt accent used only for actions (Resolve, Ask, panel links) and the focus ring. Status is a coloured dot beside its word (sage, amber, orange, red for the tiers; the same dots for run status), identical on every page. The word is always there; colour only reinforces it. The sidebar's System · Light · Dark switch picks the theme; System follows the operating system, and the choice is kept in a cookie so no script is needed.

**Type.** Geist and Geist Mono, self-hosted in `static/fonts` (SIL OFL, licence beside them) so the dashboard stays fully offline. Mono only for ids (`H-`, `E-`, `S07`), formulas and run names. `tabular-nums` everywhere. 14px base, 20px page titles.

**Layout.** 4px spacing scale, one 6px radius, one shadow step. Sidebar collapses to a top bar with a scrolling nav under 860px; the overview strip puts the tier bar on its own row under 1180px.

**Speed.** Pages read each checkpoint thread once per request (`data._snapshots`), and `src.graph.threads` lists thread ids with one query instead of deserialising every checkpoint. After a full 60-day replay a page renders in about 0.2 s (it was 12 to 32 s).

**Words.** Each action has one label everywhere: the queue, the CLI and the help text all say "Resolve". Every decision shows its plain-language `DECISION_HELP` line under the option, not in a tooltip. Empty states say what is empty and why.
