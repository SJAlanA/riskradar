"""The shared autouse fixture (contract section 2). Owner: Ishitha.

Every test gets its own memory DB, checkpoint DB and outputs directory, and runs offline, so test runs
never leak state into each other or into ``data/state/`` and ``outputs/``. Keep other fixtures in your
own test files.
"""

import pytest


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "state" / "memory.sqlite"))
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "state" / "checkpoints.sqlite"))
    monkeypatch.setenv("RISKRADAR_OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setenv("RISKRADAR_OFFLINE", "1")
    return tmp_path
