"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def no_espn_kickoff_check(monkeypatch):
    """The results job checks kickoff times against ESPN; tests never call ESPN."""
    monkeypatch.setattr("src.results_job.earlier_espn_kickoffs", lambda games: ({}, ""))
