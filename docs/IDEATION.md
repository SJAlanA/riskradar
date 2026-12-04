# Ideation

Editor: Ishitha. This records the idea the team chose, the criteria it was judged on and why it won. Each owner may add notes in their own marked section.

## The idea

**Risk Radar:** an early-warning system that replays real trade, sanctions and weather data against a small manufacturer's suppliers and produces a cited daily risk brief, with humans deciding anything high-stakes.

## Criteria

| Criterion | What it asks |
| --- | --- |
| Fit | Does the problem need several agents with distinct jobs, and does it exercise orchestration, memory, guardrails, security and MLOps (the six focus areas)? |
| Data availability | Can we get real, free, legally reusable data, and freeze it so results are reproducible offline? |
| Demo risk | Can a live demo work in under three minutes with no network and no API key? |
| Effort balance across six people | Does every person own one agent and one focus area of comparable size? |

## Why Risk Radar won

From the project proposal:

- **A real gap.** Supplier-risk platforms exist but are priced for large enterprises; a small manufacturer has nothing affordable. A January 2026 Cambridge study (AlMahri, Xu and Brintrup, arXiv:2601.09680) showed agents can do the monitoring for about $0.08 per disruption analysed, but most tools recommend actions and few show where each number came from. Risk Radar deliberately recommends nothing and cites everything.
- **Fit for six agents.** The work splits naturally into reading the news, predicting late deliveries, scoring exposure, reviewing the result, writing the brief and routing it all, and each split maps to one focus area (security, MLOps, inter-agent communication, guardrails, memory, task division).
- **Free, freezable data.** The Federal Register, the OFAC sanctions list, GDELT news and Open-Meteo weather are public, so the archive can be frozen once and replayed offline; the company and its delivery history are synthetic, with six disruptions planted so early warning can be measured.
- **Builds on what we had.** The previous assignment gave a working LangGraph design with an orchestrator, deterministic tools, a review agent that sends work back and human approval for high-risk cases.

## Owner notes

<!-- ishitha:start -->
The deciding factor for orchestration was that the problem has a natural parallel step (news and delivery history are independent) followed by steps that need both, and several points where a human must decide. That gives the orchestrator real routing to do (fork and join, review loops, pauses) rather than a fixed chain.
<!-- ishitha:end -->

<!-- juee:start -->
<!-- juee:end -->

<!-- parth:start -->
<!-- parth:end -->

<!-- shruti:start -->
<!-- shruti:end -->

<!-- alan:start -->
<!-- alan:end -->

<!-- iris:start -->
<!-- iris:end -->
