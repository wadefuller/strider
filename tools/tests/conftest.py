"""Shared test setup: no test may open a connection to Garmin."""
import pytest

from strider import garmin_fetch as GF


@pytest.fixture(autouse=True)
def garmin_reachable(monkeypatch):
    """The reachability check (a TCP connect to Garmin) answers "reachable" unless a test says otherwise."""
    state = {"up": True, "asked": 0}

    def reachable(*a, **k):
        state["asked"] += 1
        return state["up"]
    monkeypatch.setattr(GF, "reachable", reachable)
    return state
