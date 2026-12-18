"""S5 (#35): Anthropic sign-in for preflight. Dev runs on GitHub Actions sign in keylessly with
Workload Identity Federation (WIF); laptop runs use an API key. Preflight accepts either, fails
clearly on a partial WIF set or on neither, and still makes the free models.retrieve call that
proves sign-in works. No network, no API: the SDK is replaced by a fake."""

import sys
from types import SimpleNamespace

import pytest

from spikes import s5 as main
from spikes import s5_common as cm

ALL = ("ANTHROPIC_API_KEY",) + cm.WIF_REQUIRED + cm.WIF_OPTIONAL


@pytest.fixture
def clean(monkeypatch, tmp_path):
    for k in ALL + ("ANTHROPIC_AUTH_TOKEN", "OPENREVIEW_USERNAME", "OPENREVIEW_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    tok = tmp_path / "gha-jwt"
    tok.write_text("header.payload.signature")
    return tok


def set_wif(monkeypatch, tok, skip=()):
    vals = {"ANTHROPIC_FEDERATION_RULE_ID": "fdrl_test", "ANTHROPIC_ORGANIZATION_ID": "org-test",
            "ANTHROPIC_SERVICE_ACCOUNT_ID": "svac_test", "ANTHROPIC_WORKSPACE_ID": "wrkspc_test",
            "ANTHROPIC_IDENTITY_TOKEN_FILE": str(tok)}
    for k, v in vals.items():
        if k not in skip:
            monkeypatch.setenv(k, v)


# ---- anthropic_auth ---------------------------------------------------------------------------------
def test_key_only(clean, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    assert cm.anthropic_auth() == ("api key", "")


def test_wif_only(clean, monkeypatch):
    set_wif(monkeypatch, clean)
    assert cm.anthropic_auth() == ("workload identity", "")


def test_wif_without_workspace_is_complete(clean, monkeypatch):
    set_wif(monkeypatch, clean, skip=("ANTHROPIC_WORKSPACE_ID",))   # optional per the WIF docs
    assert cm.anthropic_auth()[0] == "workload identity"


def test_partial_wif_names_what_is_missing(clean, monkeypatch):
    set_wif(monkeypatch, clean, skip=("ANTHROPIC_SERVICE_ACCOUNT_ID", "ANTHROPIC_IDENTITY_TOKEN_FILE"))
    mode, why = cm.anthropic_auth()
    assert mode is None
    assert "incomplete workload identity" in why
    assert "ANTHROPIC_SERVICE_ACCOUNT_ID" in why and "ANTHROPIC_IDENTITY_TOKEN_FILE" in why
    assert "ANTHROPIC_ORGANIZATION_ID" not in why


def test_wif_token_file_not_written(clean, monkeypatch, tmp_path):
    set_wif(monkeypatch, tmp_path / "never-written")
    mode, why = cm.anthropic_auth()
    assert mode is None and "token file" in why
    assert str(tmp_path) not in why                                     # paths and values never echoed


def test_neither(clean):
    mode, why = cm.anthropic_auth()
    assert mode is None
    assert "ANTHROPIC_API_KEY" in why and "ANTHROPIC_FEDERATION_RULE_ID" in why


def test_key_wins_over_partial_wif(clean, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setenv("ANTHROPIC_FEDERATION_RULE_ID", "fdrl_test")      # the SDK also prefers the key
    assert cm.anthropic_auth()[0] == "api key"


# ---- preflight's anthropic line -----------------------------------------------------------------------
class DeadHttp:
    max_retries = 3

    def get(self, *a, **kw):
        raise RuntimeError("offline")

    post = get


@pytest.fixture
def preflight(clean, monkeypatch, tmp_path):
    monkeypatch.setattr(cm, "OUT", tmp_path / "s5")
    monkeypatch.setattr(cm, "http", lambda s5, **kw: DeadHttp())
    calls = []

    class FakeAnthropic:
        def __init__(self):
            calls.append("init")
            self.models = SimpleNamespace(retrieve=lambda m: calls.append(("retrieve", m)))
            self.messages = SimpleNamespace(batches=SimpleNamespace(list=lambda limit: calls.append("batches")))
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=FakeAnthropic))
    s5, cfg = cm.load_s5(), cm.load_pipeline()

    def run(capsys):
        main.phase_preflight(SimpleNamespace(), s5, cfg)
        line = next(l for l in capsys.readouterr().out.splitlines() if l.strip().startswith("anthropic "))
        return line, calls
    run.model = s5["judge"]["model"]
    run.token = clean
    return run


@pytest.mark.parametrize("how", ["key", "wif"])
def test_preflight_signs_in_with_key_or_wif(preflight, monkeypatch, capsys, how):
    if how == "key":
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    else:
        set_wif(monkeypatch, preflight.token)
    line, calls = preflight(capsys)
    assert line.split()[1] == "ok"
    assert ("api key" if how == "key" else "workload identity") in line
    assert ("retrieve", preflight.model) in calls                       # free call proves sign-in
    assert "sk-test" not in line


@pytest.mark.parametrize("skip, expect", [
    (("ANTHROPIC_ORGANIZATION_ID",), "missing ANTHROPIC_ORGANIZATION_ID"),
    (tuple(cm.WIF_REQUIRED + cm.WIF_OPTIONAL), "no Anthropic sign-in"),
])
def test_preflight_fails_clearly_without_complete_sign_in(preflight, monkeypatch, capsys, skip, expect):
    set_wif(monkeypatch, preflight.token, skip=skip)
    line, calls = preflight(capsys)
    assert "FAIL" in line and expect in line
    assert calls == []                                                   # no client built, no call made
