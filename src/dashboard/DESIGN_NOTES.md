# Dashboard design notes

Owner: Ishitha. Written before the markup, from the team's design rules (the taste rules of `scroll-craft`, adapted for a working tool).

**Feel.** Freight desk, calm, dense, legible. An operations console a risk analyst keeps open all day: rows and hairlines, not cards. The open review queue is the primary element on the first page, and every other page exists to answer a question the queue raises (what happened that day, what is driving this supplier, where did this number come from).

**The one thing a template dashboard does not do.** Every number opens its provenance chain inline. A score, a dollar figure or a probability is a disclosure (`<details>`): open it and you see the formula, the tool that computed it, its exact inputs and the dated sources, without leaving the row. Pending human decisions sit next to the number they affect.

**Palette (six roles, light and dark).** Cool off-white canvas, white surface, ink-navy text, a tinted slate for secondary text, and one cobalt accent used only for the primary action (Resolve, Ask) and the focus ring. Tier colours are status, not decoration: a muted warm ramp (sage, ochre, brick, crimson), one hue per tier, always next to the tier word, identical on every page. Action is cool and status is warm, so the eye never confuses "press this" with "this is risky". No pure black, no flat greys, no gradients or glow.

**Type.** One sans for the interface, a deliberate system stack led by Avenir Next (macOS), then Segoe UI Variable (Windows) and the platform sans; no web fonts, so it works fully offline and never falls back to a generic default. One mono (SF Mono, Cascadia, Menlo, Consolas) only for ids (`H-`, `E-`, `C-`, `S07`), formulas and data cells. `tabular-nums` on every number and date. Modest headings; body text held to about 70 characters.

**Layout.** Left-aligned on a 4px spacing scale, one 4px corner radius everywhere, one elevation step for the sticky header. Tight spacing inside a group, generous between groups.

**Words.** Each action has one label everywhere: the queue, the CLI and the help text all say "Resolve". Every decision shows its plain-language `DECISION_HELP` line under the option, not in a tooltip. Empty states say what is empty and why.
