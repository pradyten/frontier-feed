"""Shared test set-up."""

import copy

import pytest

from frontier_feed import config

_real_load = config.load


@pytest.fixture(autouse=True)
def no_production_console_figures(monkeypatch):
    """config `ledger.console` holds the owner's real Console readings. Tests that run whole nights
    mustn't be compared against them (their ledgers hold test spend), so runs inside tests see an
    empty list; tests of the comparison set their own figures."""
    cfg = copy.deepcopy(_real_load())
    cfg["ledger"]["console"] = []
    monkeypatch.setattr(config, "load", lambda: cfg)
