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
def no_card_network(monkeypatch, tmp_path_factory):
    """The cards stage fetches metadata and full text over the network (#57). Tests never do: by
    default every paper has no text (skipped, counted); card tests pass their own fakes.
    The stage reads the reader profile from config/: tests get a synthetic local one (the real
    file is gitignored and absent here); a test of the example-profile alert removes it."""
    from frontier_feed.cards import fulltext, stage
    root = tmp_path_factory.mktemp("root")
    (root / "config").mkdir()
    (root / "config" / "reader_profile.local.yaml").write_text("strong_in: [testing]\n", encoding="utf-8")
    (root / "config" / "reader_profile.example.yaml").write_text(
        (config.ROOT / "config" / "reader_profile.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(stage, "ROOT", root)
    monkeypatch.setattr(fulltext, "fetch", lambda http, paper, stats, give_up_at=None, limits=None, clock=None: None)
    monkeypatch.setattr(stage, "_details", lambda http, meta: None)
