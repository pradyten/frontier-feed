"""Run log, status line, night alerts and alert delivery (#56). No network: MemoryStorage, a fake
clock and a fake gh."""

import json
import logging
from datetime import date, datetime, timezone

import pytest

from frontier_feed import alerts, config, job, pacer, runlog
from frontier_feed.storage import MemoryStorage

CFG = config.load()
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)

CARD_TEXT = "Quokka lattices teach robots origami folding at sunrise"
PROFILE_TEXT = "the reader loves tangerine telescopes and velvet circuits"
GESTURE_TEXT = "swiped past marmalade nebula card twice before lunch"
SECRETS = ("Quokka", "tangerine", "marmalade")


@pytest.fixture(autouse=True)
def _clean_registry():
    runlog.reset()
    yield
    runlog.reset()


class FakeGh:
    """Records gh calls; `issue list` returns `existing`."""

    def __init__(self, existing=(), fail_on=()):
        self.calls, self.existing, self.fail_on = [], list(existing), set(fail_on)

    def __call__(self, *args):
        self.calls.append(args)

        class R:
            pass
        r = R()
        r.stdout, r.returncode = "", 0
        if args[:2] == ("issue", "list"):
            r.stdout = json.dumps(self.existing)
        if any(flag in args for flag in self.fail_on):
            r.returncode = 1
        return r

    def created(self):
        return [a for a in self.calls if a[:2] == ("issue", "create")]


def actions_env(monkeypatch, owner="owner-login"):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GH_TOKEN", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", owner)
    monkeypatch.delenv("FF_INJECT_FAILURE", raising=False)
    monkeypatch.delenv("FF_SCHEDULE", raising=False)


def _arg(call, flag):
    return [call[i + 1] for i, a in enumerate(call) if a == flag]


# ---- safe() ---------------------------------------------------------------------------------
def test_safe_keeps_counts_and_drops_text():
    counts = {"kept:ai_ml": 3, "usd": 0.12, "errors": ["KeyError"], "ok": True,
              "headline": "Short", "note": "three words here", "card": {"slides": [CARD_TEXT]},
              "weird key with spaces": 1, "obj": object()}
    out = runlog.safe(counts)
    assert out["kept:ai_ml"] == 3 and out["usd"] == 0.12 and out["errors"] == ["KeyError"] and out["ok"]
    assert out["headline"] == "[redacted]"           # a content key, even when it looks harmless
    assert out["note"] == "[redacted]"               # a sentence never passes
    assert out["card"] == {"slides": "[redacted]"}
    assert out["obj"] == "[redacted]" and "weird key with spaces" not in out
    assert "Quokka" not in json.dumps(out)


def test_guard_redacts_registered_content_from_any_output(capsys):
    runlog.protect({"slides": [{"text": CARD_TEXT}]})
    with runlog.Guard():
        print("triage: done (12 kept)")
        print(f"oops {CARD_TEXT.lower()}!")
        # no handler and no propagation: the record goes to logging's last-resort handler, which
        # writes to the current sys.stderr, as the job's loggers do in Actions
        lg = logging.getLogger("frontier_feed.guard_test")
        lg.propagate = False
        lg.warning("partial: robots origami folding at sunrise ok")
    out = capsys.readouterr()
    assert "triage: done (12 kept)" in out.out
    assert "Quokka" not in out.out + out.err and "origami folding" not in out.out + out.err
    assert "[redacted" in out.out and "[redacted" in out.err


# ---- alert delivery -------------------------------------------------------------------------
def test_alert_is_assigned_to_the_owner_and_mentions_them(monkeypatch):
    actions_env(monkeypatch)
    gh = FakeGh()
    monkeypatch.setattr(alerts, "_gh", gh)
    assert alerts.open_issue("Nightly collect run failed (2026-12-07)", "The run raised KeyError.",
                             labels=("bug",)) == "opened"
    (call,) = gh.created()
    assert _arg(call, "--assignee") == ["owner-login"] and _arg(call, "--label") == ["bug"]
    assert _arg(call, "--body")[0].endswith("cc @owner-login")


def test_alert_falls_back_without_label_then_without_assignee(monkeypatch):
    actions_env(monkeypatch)
    gh = FakeGh(fail_on={"--label", "--assignee"})
    monkeypatch.setattr(alerts, "_gh", gh)
    assert alerts.open_issue("T", "b", labels=("needs-decision",)) == "opened"
    created = gh.created()
    # label + assignee, assignee only, label only, then bare
    assert len(created) == 4 and "--assignee" not in created[-1] and "--label" not in created[-1]
    assert _arg(created[2], "--label") == ["needs-decision"] and "--assignee" not in created[2]
    assert "cc @owner-login" in _arg(created[-1], "--body")[0]      # the mention still notifies


def test_existing_unassigned_alert_gets_assigned(monkeypatch):
    actions_env(monkeypatch)
    gh = FakeGh(existing=[{"number": 7, "title": "T", "assignees": []}])
    monkeypatch.setattr(alerts, "_gh", gh)
    assert alerts.open_issue("T", "b") == "exists"
    assert ("issue", "edit", "7", "--add-assignee", "owner-login") in gh.calls
    gh2 = FakeGh(existing=[{"number": 7, "title": "T", "assignees": [{"login": "owner-login"}]}])
    monkeypatch.setattr(alerts, "_gh", gh2)
    alerts.open_issue("T", "b")
    assert not any(a[:2] == ("issue", "edit") for a in gh2.calls)


def test_owner_login_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY_OWNER", raising=False)
    monkeypatch.setenv("GH_REPO", "someone/private-job")
    assert alerts.owner() == "someone"
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "bad login; rm")
    assert alerts.owner() is None
    monkeypatch.delenv("GITHUB_REPOSITORY_OWNER")
    monkeypatch.delenv("GH_REPO")
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert alerts.owner() is None


# ---- injected failure: the issue and the status line ----------------------------------------
def test_injected_failure_opens_the_issue_and_sets_the_status_line(monkeypatch, capsys):
    actions_env(monkeypatch)
    monkeypatch.setenv("FF_INJECT_FAILURE", "true")
    s = MemoryStorage()
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: T0)
    gh = FakeGh()
    monkeypatch.setattr(alerts, "_gh", gh)
    assert job.main(["watchdog"]) == 1
    titles = [_arg(c, "--title")[0] for c in gh.created()]
    assert "Nightly watchdog run failed (2026-12-07)" in titles
    call = gh.created()[titles.index("Nightly watchdog run failed (2026-12-07)")]
    assert _arg(call, "--assignee") == ["owner-login"] and "InjectedFailure" in _arg(call, "--body")[0]
    status, _ = s.get_json("cards", "status.json")
    assert status["alerts"] == ["watchdog run failed: InjectedFailure"]
    assert status["line"] == "The last watchdog run failed"
    # the watchdog itself didn't run (no stale-publish alert): the failure came first
    assert not any(t.startswith("No night published") for t in titles)
    # the next good run closes it
    monkeypatch.delenv("FF_INJECT_FAILURE")
    gh2 = FakeGh(existing=[{"number": 3, "title": "Nightly watchdog run failed (2026-12-07)"}])
    monkeypatch.setattr(alerts, "_gh", gh2)
    job.main(["watchdog"])
    assert ("issue", "close", "3", "--comment", "The next run of this kind succeeded.") in gh2.calls


# ---- night outcomes: zero cards, cap, run log; no content in logs ----------------------------
class FakeCards:
    """Stands in for the cards stage (#57): records a pacer plan, and misbehaves on purpose by
    printing, logging and storing card, profile and gesture content."""
    name, final = "cards", False

    def __init__(self, n_cards=0, reached=None, leak=True):
        self.n, self.reached, self.leak = n_cards, reached, leak

    def start(self, night, stage, now):
        card = {"headline": CARD_TEXT, "slides": [{"text": CARD_TEXT}]}
        gestures = [{"card": "c1", "event": GESTURE_TEXT}]
        runlog.protect([card, gestures])               # what #57 / M1b do with what they read
        plan = pacer.plan_night(date.fromisoformat(night["night"]), 0.0, CFG, reached=self.reached)
        pacer.record(stage, plan)
        stage["counts"].update({"written": self.n, "card": card})
        if self.leak:
            stage["note"] = CARD_TEXT
            print("debug card:", CARD_TEXT)
            print("debug profile:", PROFILE_TEXT)
            lg = logging.getLogger("frontier_feed.fake_cards")
            lg.propagate = False                        # last-resort handler -> sys.stderr, as in Actions
            lg.warning("gesture %s", GESTURE_TEXT)
        return None

    def check(self, night, stage, now):
        return True


class PublishN(job.Publish):
    def __init__(self, s, cfg, n):
        super().__init__(s, cfg)
        self.n = n

    def start(self, night, stage, now):
        r = super().start(night, stage, now)
        night["published"]["cards"] = stage["counts"]["cards"] = self.n
        return r


def run_night(monkeypatch, tmp_path, n_cards=0, reached=None, dry_run=False):
    s = MemoryStorage()
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "reader_profile.local.yaml").write_text(
        f"interests:\n  - {PROFILE_TEXT}\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: T0)
    monkeypatch.setattr(job, "stages", lambda st, cfg, dry: [FakeCards(n_cards, reached), PublishN(st, cfg, n_cards)])
    gh = FakeGh()
    monkeypatch.setattr(alerts, "_gh", gh)
    argv = ["submit", "--night", "2026-12-07"] + (["--dry-run"] if dry_run else [])
    return s, gh, job.main(argv)


def test_night_with_no_cards_alerts_and_logs_counts_only(monkeypatch, tmp_path, capsys):
    actions_env(monkeypatch)
    s, gh, code = run_night(monkeypatch, tmp_path, n_cards=0)
    assert code == 0
    titles = [_arg(c, "--title")[0] for c in gh.created()]
    assert "Night published no cards (2026-12-07)" in titles
    status, _ = s.get_json("cards", "status.json")
    assert status["last_night"]["cards"] == 0 and "Last night published no cards" in status["notices"]
    log, _ = s.get_json("job", "runlog/2026-12.json")
    rec = log["runs"][-1]["nights"][0]
    assert rec["close_reason"] == "complete" and rec["stages"]["cards"]["counts"]["pacer"]["cards"] >= 5   # cold start, claims check included
    assert rec["stages"]["cards"]["counts"]["card"] == {"headline": "[redacted]", "slides": "[redacted]"}
    out = capsys.readouterr()
    everything = out.out + out.err + json.dumps(log) + json.dumps(status)
    for secret in SECRETS:
        assert secret not in everything, secret
    assert "night 2026-12-07 closed=complete cards=0" in out.out


def test_cap_limited_night_opens_needs_decision_and_status_notice(monkeypatch, tmp_path, capsys):
    actions_env(monkeypatch)
    s, gh, code = run_night(monkeypatch, tmp_path, n_cards=5, reached=200)
    assert code == 0
    created = {_arg(c, "--title")[0]: c for c in gh.created()}
    call = created["Budget cap limited cards (2026-12-07)"]
    assert _arg(call, "--label") == ["needs-decision"]
    assert "Night published no cards (2026-12-07)" not in created
    status, _ = s.get_json("cards", "status.json")
    assert status["cap_notice"] is True and "The budget cap limited last night's cards" in status["notices"]
    out = capsys.readouterr()
    assert all(x not in out.out + out.err for x in SECRETS)


def test_placeholder_and_dry_nights_do_not_raise_zero_card_alerts(monkeypatch, tmp_path):
    actions_env(monkeypatch)
    _, gh, _ = run_night(monkeypatch, tmp_path, n_cards=0, dry_run=True)
    assert not any("no cards" in _arg(c, "--title")[0] for c in gh.created())
    night = {"night": "2026-12-07", "dry_run": False, "closed": True, "close_reason": "complete",
             "published": {"cards": 0}, "stages": [{"name": "cards", "status": "done", "counts": {"not_built": 1}}]}
    assert job.cards_ran(night) is False
    assert job.night_alerts([night]) == []


def test_failed_night_alerts(monkeypatch):
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append((t, b, labels)))
    night = {"night": "2026-12-07", "dry_run": False, "closed": True, "close_reason": "failed",
             "published": {"cards": 0},
             "stages": [{"name": "triage", "status": "failed", "failures": 3, "last_error": "KeyError", "counts": {}},
                        {"name": "cards", "status": "skipped", "counts": {}}]}
    assert job.night_alerts([night]) == ["Night ended with a failed stage (2026-12-07)"]
    assert "triage (KeyError)" in opened[0][1] and opened[0][2] == ("bug",)


def test_label_only_is_tried_before_bare(monkeypatch):
    actions_env(monkeypatch)
    gh = FakeGh(fail_on={"--assignee"})                 # e.g. an organization owner
    monkeypatch.setattr(alerts, "_gh", gh)
    assert alerts.open_issue("T", "b", labels=("bug",)) == "opened"
    assert _arg(gh.created()[-1], "--label") == ["bug"] and len(gh.created()) == 3


# ---- guard: short profile values, line splits ----------------------------------------------
def test_one_word_and_short_profile_values_are_protected(tmp_path, capsys):
    prof = tmp_path / "p.yaml"
    prof.write_text("interests: [robotics, programming, C++]\nstyle: velvet circuits\nlevel: 3\n", encoding="utf-8")
    assert runlog.protect_profile(prof)
    with runlog.Guard():
        print("interest: robotics")
        print("Programming, mostly")
        print("likes c++ a lot")
        print("tone is Velvet   Circuits today")
        print("triage: done kept:robotics=12 survivors=40")       # an identifier, not the word
        print("level 3 of 5")                                       # numbers aren't registered
    out = capsys.readouterr().out.splitlines()
    assert out[:4] == ["[redacted: line held protected content]"] * 4
    assert out[4] == "triage: done kept:robotics=12 survivors=40"
    assert out[5] == "level 3 of 5"


def test_content_split_across_two_lines_is_caught(capsys):
    runlog.protect(PROFILE_TEXT)
    with runlog.Guard():
        print("start")
        print("the reader loves")
        print("tangerine telescopes, more")
        print("end")
    out = capsys.readouterr().out.splitlines()
    assert out == ["start", "[redacted: line held protected content]",
                   "[redacted: line held protected content]", "end"]


def test_interrupt_traceback_stays_inside_the_guard(monkeypatch, capsys):
    s = MemoryStorage()
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(alerts, "in_actions", lambda: False)

    def interrupted(*a):
        raise KeyboardInterrupt(CARD_TEXT)
    monkeypatch.setattr(job, "_run", interrupted)
    with pytest.raises(SystemExit) as e:
        job.main(["collect"])
    assert e.value.code == 130
    out = capsys.readouterr()
    assert "KeyboardInterrupt" in out.err and "Quokka" not in out.out + out.err


# ---- injected failure only on "true" -------------------------------------------------------
@pytest.mark.parametrize("value", ["false", "0", "no", ""])
def test_injected_failure_needs_true(monkeypatch, value):
    monkeypatch.setenv("FF_INJECT_FAILURE", value)
    job._inject_failure()                                # doesn't raise
    monkeypatch.setenv("FF_INJECT_FAILURE", " TRUE ")
    with pytest.raises(job.InjectedFailure):
        job._inject_failure()


# ---- closing night alerts ------------------------------------------------------------------
def _night(close_reason="complete", cards=0, cards_counts=None, failed_stage=False, cap=False):
    counts = dict(cards_counts or {"written": cards})
    if cap:
        counts["pacer"] = {"cap_limited": True, "cards": cards, "affordable": cards, "demand": 50,
                           "limited_by": "ceiling"}
    stages = [{"name": "triage", "status": "failed" if failed_stage else "done", "counts": {},
               **({"failures": 3, "last_error": "KeyError"} if failed_stage else {})},
              {"name": "cards", "status": "done", "counts": counts}]
    return {"night": "2026-12-08", "dry_run": False, "closed": True, "close_reason": close_reason,
            "published": {"cards": cards}, "stages": stages}


def _closes(monkeypatch, night):
    closed, opened = [], []
    monkeypatch.setattr(alerts, "close_issues", lambda prefix, comment: closed.append(prefix) or 0)
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(t))
    job.night_alerts([night])
    return closed, opened


def test_good_night_without_cards_stage_still_clears_failed_night_alerts(monkeypatch):
    closed, opened = _closes(monkeypatch, _night(cards_counts={"not_built": 1}))
    assert closed == [job.NIGHT_FAILED] and opened == []


def test_cap_limited_night_with_cards_clears_both(monkeypatch):
    closed, opened = _closes(monkeypatch, _night(cards=5, cap=True))
    assert closed == [job.NIGHT_FAILED, job.NO_CARDS]
    assert opened == ["Budget cap limited cards (2026-12-08)"]


def test_zero_card_night_does_not_clear_no_cards(monkeypatch):
    closed, opened = _closes(monkeypatch, _night(cards=0))
    assert closed == [job.NIGHT_FAILED] and opened == ["Night published no cards (2026-12-08)"]


def test_failed_night_clears_nothing(monkeypatch):
    closed, opened = _closes(monkeypatch, _night("failed", failed_stage=True))
    assert closed == [] and opened == ["Night ended with a failed stage (2026-12-08)"]
