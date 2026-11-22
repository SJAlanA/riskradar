from datetime import date, timedelta
from itertools import pairwise

from src import llm, memory
from src.state import initial_state


def test_selective_recall_bounds_input_over_sixty_days(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    retained, full = [], []
    for index in range(60):
        day = (date(2026, 7, 15) + timedelta(days=index)).isoformat()
        state = initial_state("curve", day, previous=memory.previous_results("curve", day))
        baseline = [{"role": "user", "content": "Supplier fact " * 200}]
        for enabled, values in [(True, retained), (False, full)]:
            messages = memory.apply_context_strategy(baseline, state, enabled)
            values.append(llm.estimate_tokens("".join(m["content"] for m in messages)))
        memory.save_day(
            "curve",
            day,
            {
                "status": "complete",
                "headline": "Headline for replay day",
                "brief": {"markdown": "Full text from the saved risk brief. " * 40},
            },
        )
    assert all(0.8 * retained[9] <= tokens <= 1.2 * retained[9] for tokens in retained[9:])
    assert all(new > prior for prior, new in pairwise(full))
