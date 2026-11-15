"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def no_espn_kickoff_check(monkeypatch):
    """The results job checks kickoff times against ESPN; tests never call ESPN."""
    monkeypatch.setattr("src.results_job.espn_kickoff_corrections", lambda games: ({}, ""))
    monkeypatch.setattr("src.schedule_check.espn_kickoff_corrections", lambda games, fetch_day=None: ({}, ""))
