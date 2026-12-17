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


@pytest.fixture(autouse=True)
def no_card_network(monkeypatch):
    """The cards stage fetches metadata and full text over the network (#57). Tests never do: by
    default every paper has no text (skipped, counted); card tests pass their own fakes."""
    from frontier_feed.cards import fulltext, stage
    monkeypatch.setattr(fulltext, "fetch", lambda http, paper, stats, give_up_at=None: None)
    monkeypatch.setattr(stage, "_details", lambda http, meta: None)
