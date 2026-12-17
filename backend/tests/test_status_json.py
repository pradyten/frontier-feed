"""status.json for the phone's status screen (#60): sources_failed, open_alerts across runs, the
budget block, and the contract with schemas/status.schema.json. No network: MemoryStorage, a fake
clock and the real job.main."""

import copy
import json
from datetime import datetime, timedelta, timezone

import jsonschema
import pytest

from frontier_feed import alerts, config, job, status_json
from frontier_feed.storage import MemoryStorage

SCHEMA = json.loads((config.ROOT / "schemas" / "status.schema.json").read_text(encoding="utf-8"))
EXAMPLE = config.ROOT / "schemas" / "examples" / "status.example.json"
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)
# What must never reach status.json: hosts, error classes, a workspace id, a key, the schedule
FORBIDDEN = ("oaipmh", "arxiv.org", "HttpError", "workspace", "wrkspc", "sk-ant", "cron", "FF_SCHEDULE",
             "api_key", "secret")


def validate(status: dict) -> None:
    jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker()).validate(status)


# ---- sources_failed --------------------------------------------------------------------------
@pytest.mark.parametrize("err,cat", [
    ("HttpError:503@oaipmh.arxiv.org", "server_error"), ("HttpError:429@api.openalex.org", "rate_limited"),
    ("HttpError:403@example.org", "refused"), ("HttpError:404@example.org", "client_error"),
    ("HttpError:ReadTimeout@example.org", "timeout"), ("HttpError:timeout@example.org", "timeout"),
    ("HttpError:ConnectError@example.org", "network"), ("HttpError:too_large@example.org", "too_large"),
    ("HttpError:network", "network"), ("OaiError:badResumptionToken", "source_error"),
    ("ParseError", "parse_error"), ("JSONDecodeError", "parse_error"), ("KeyError", "error"),
    ("not_reached", "not_reached"), (None, "unknown"), ("", "unknown"),
])
def test_reason_is_a_fixed_category(err, cat):
    assert status_json.reason(err) == cat
    assert cat in status_json.REASONS
    assert cat in SCHEMA["properties"]["last_night"]["properties"]["sources_failed"]["items"]["properties"]["reason"]["enum"]


def test_sources_failed_reads_stage_records_and_counts_without_error_text():
    night = {"stages": [
        {"name": "triage", "sources_failed": {"arxiv:cs": "HttpError:503@oaipmh.arxiv.org?key=abc",
                                              "arxiv:stat": "not_reached"},
         "counts": {"source_failed:arxiv:cs": 1, "source_failed:arxiv:stat": 1, "source_failed:arxiv:math": 1,
                    "curated_failed:ReadTimeout": 1, "kept:ai_ml": 3}},
        {"name": "cards", "counts": {"source_failed:x": 0}},          # zero counts aren't failures
    ]}
    out = status_json.sources_failed(night)
    assert out == [{"name": "arxiv:cs", "reason": "server_error"},
                   {"name": "arxiv:math", "reason": "unknown"},    # an older night: count only
                   {"name": "arxiv:stat", "reason": "not_reached"},
                   {"name": "curated", "reason": "timeout"}]
    assert "key=" not in json.dumps(out) and "oaipmh" not in json.dumps(out)
    assert status_json.sources_failed({"stages": [{"name": "triage", "counts": {"kept:ai_ml": 2}}]}) == []


# ---- open_alerts -----------------------------------------------------------------------------
def test_open_alerts_applies_the_journal_in_order():
    t1 = T0 + timedelta(hours=1)
    prev = [{"title": "Night ended with a failed stage (2026-12-05)", "opened": "2026-12-05T08:00:00+00:00"},
            {"title": "Source failed: arXiv (2026-12-06)", "opened": "2026-12-06T08:00:00+00:00"}]
    journal = [("close", "Night ended with a failed stage"),
               ("open", "Night ended with a failed stage (2026-12-07)"),
               ("open", "Source failed: arXiv (2026-12-06)")]          # already open: keeps its time
    out = status_json.open_alerts(prev, journal, t1)
    assert out == [{"title": "Source failed: arXiv (2026-12-06)", "opened": "2026-12-06T08:00:00+00:00"},
                   {"title": "Night ended with a failed stage (2026-12-07)", "opened": "2026-12-07T03:00:00+00:00"}]
    assert status_json.open_alerts(None, [], t1) == []
    many = [("open", f"Alert {i:03d}") for i in range(80)]
    assert len(status_json.open_alerts([], many, t1)) == status_json.MAX_OPEN_ALERTS


def test_alert_calls_are_journalled_in_and_out_of_actions(monkeypatch):
    alerts.reset_journal()
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    alerts.open_issue("A (1)", "body")
    alerts.close_issues("B", "done")
    assert alerts.journal() == [("open", "A (1)"), ("close", "B")]
    alerts.reset_journal()
    assert alerts.journal() == []


@pytest.fixture
def run(monkeypatch):
    s, clock = MemoryStorage(), {"now": T0}
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    for k in ("FF_SCHEDULE", "FF_RUN_STARTED", "FF_INJECT_FAILURE"):
        monkeypatch.delenv(k, raising=False)

    def go(*argv, fail=False, at=None):
        clock["now"] = at or clock["now"]
        if fail:
            monkeypatch.setenv("FF_INJECT_FAILURE", "true")
        else:
            monkeypatch.delenv("FF_INJECT_FAILURE", raising=False)
        code = job.main(list(argv))
        return code, s.get_json("cards", "status.json")[0]
    return go


def test_open_alerts_persist_across_collect_runs_and_clear_when_closed(run):
    code, st = run("submit", "--dry-run", "--night", "2026-12-07", fail=True)
    assert code == 1
    sub = {"title": "Nightly submit run failed (2026-12-07)", "opened": "2026-12-07T02:00:00+00:00"}
    assert st["open_alerts"] == [sub]
    # two collect runs: the first fails (its own alert opens), the submit alert stays open
    code, st = run("collect", fail=True, at=T0 + timedelta(hours=1))
    assert code == 1 and st["alerts"] == ["collect run failed: InjectedFailure"]
    col = {"title": "Nightly collect run failed (2026-12-07)", "opened": "2026-12-07T03:00:00+00:00"}
    assert st["open_alerts"] == [sub, col]
    validate(st)
    # the next collect succeeds: it closes its own kind's alert and leaves the submit one alone
    code, st = run("collect", at=T0 + timedelta(hours=2))
    assert code == 0 and st["alerts"] == []                   # this run's alerts only
    assert st["open_alerts"] == [sub]                         # across runs, with its first time
    validate(st)
    # a good submit clears the last one
    code, st = run("submit", "--dry-run", "--night", "2026-12-08", at=T0 + timedelta(days=1))
    assert code == 0 and st["open_alerts"] == []
    validate(st)


def test_a_new_run_does_not_inherit_the_last_runs_journal(run):
    run("collect", fail=True)
    code, st = run("collect", at=T0 + timedelta(hours=1))
    assert code == 0 and st["open_alerts"] == []


# ---- budget ----------------------------------------------------------------------------------
def test_budget_block_comes_from_the_ledger_and_the_config_cap(monkeypatch, run):
    code, st = run("submit", "--dry-run", "--night", "2026-12-07")
    assert code == 0
    cap = float(config.load()["budget"]["monthly_cap_usd"])
    spent = st["meters"]["spend_usd"]                 # the ledger's month total (config adjustments included)
    assert st["budget"] == {"month": "2026-12", "spent_usd": spent, "cap_usd": cap, "cap_hit": spent >= cap}
    validate(st)
    # the cap is read from config: change config and the block follows (nothing hardcoded)
    cfg = copy.deepcopy(config.load())
    cfg["budget"]["monthly_cap_usd"] = 7.5
    monkeypatch.setattr(config, "load", lambda: cfg)
    code, st = run("collect", at=T0 + timedelta(hours=1))
    assert st["budget"]["cap_usd"] == 7.5 and st["budget"]["cap_hit"] is (st["budget"]["spent_usd"] >= 7.5)
    cfg["budget"]["monthly_cap_usd"] = 0.5
    code, st = run("collect", at=T0 + timedelta(hours=2))
    assert st["budget"]["cap_usd"] == 0.5 and st["budget"]["cap_hit"] is (st["budget"]["spent_usd"] >= 0.5)


def test_budget_cap_hit():
    cfg = {"budget": {"monthly_cap_usd": 25}}
    assert status_json.budget({"month": "2026-12", "spend_usd": 24.99}, cfg)["cap_hit"] is False
    b = status_json.budget({"month": "2026-12", "spend_usd": 25.0, "workspace_id": "wrkspc_x",
                            "console_check": {"ok": True}}, cfg)
    assert b == {"month": "2026-12", "spent_usd": 25.0, "cap_usd": 25.0, "cap_hit": True}


# ---- privacy and the contract ----------------------------------------------------------------
def test_status_carries_no_secret_schedule_or_host(run, monkeypatch):
    monkeypatch.setenv("FF_SCHEDULE", "17 3 * * *")
    run("submit", "--dry-run", "--night", "2026-12-07", fail=True)
    _, st = run("collect", at=T0 + timedelta(hours=1))
    text = json.dumps(st)
    for word in FORBIDDEN:
        assert word not in text, word
    assert "17 3" not in text


def test_example_matches_the_schema_and_shows_the_new_blocks():
    ex = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    validate(ex)
    assert ex["last_night"]["sources_failed"] and ex["open_alerts"] and ex["budget"]
    assert not any(w in json.dumps(ex) for w in FORBIDDEN)


def test_schema_closes_the_new_blocks():
    ok = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    for path, extra in ((("budget",), {"workspace_id": "x"}), (("open_alerts", 0), {"body": "x"}),
                        (("last_night", "sources_failed", 0), {"error": "HttpError:503@host"})):
        bad = copy.deepcopy(ok)
        node = bad
        for p in path:
            node = node[p]
        node.update(extra)
        with pytest.raises(jsonschema.ValidationError):
            validate(bad)
    bad = copy.deepcopy(ok)
    bad["last_night"]["sources_failed"][0]["reason"] = "HTTP 503 at https://example.org/?key=abc"
    with pytest.raises(jsonschema.ValidationError):
        validate(bad)


def test_an_overlapping_run_s_open_alerts_are_not_lost(run, monkeypatch):
    """Submit and collect can overlap: if another run writes status.json between this run's read
    and its write, this run re-reads and applies its alert calls to the newer list."""
    run("submit", "--dry-run", "--night", "2026-12-07")
    s = job.from_env()
    real_get = s.get_json
    other = {"title": "Ledger and Console spend disagree (2026-12)", "opened": "2026-12-07T02:30:00+00:00"}
    state = {"done": False}

    def get_json(role, key):
        out = real_get(role, key)
        if key == job.STATUS_KEY and not state["done"]:        # the other run writes right after our read
            state["done"] = True
            st, _ = real_get(role, key)
            s.put_json(role, key, {**st, "open_alerts": [other]})
        return out
    monkeypatch.setattr(s, "get_json", get_json)
    code, st = run("collect", fail=True, at=T0 + timedelta(hours=1))
    assert code == 1
    assert st["open_alerts"] == [other, {"title": "Nightly collect run failed (2026-12-07)",
                                         "opened": "2026-12-07T03:00:00+00:00"}]
