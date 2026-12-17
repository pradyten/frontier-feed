"""arXiv OAI-PMH resilience (#78). The real night of 2026-12-17 failed because one OAI page kept
answering 503 ("first byte timeout") through http.py's 5 retries: the triage stage raised, the
next collect raised again, and the night closed with 0 cards.

Only the network edge is fake here (an httpx MockTransport speaking OAI-PMH); the Http client,
the retry policy from config, the unit harvest, the job bucket, the stage machine and job.main
are the real ones. Synthetic data throughout.
"""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS
from urllib.parse import parse_qs

import httpx
import pytest

from frontier_feed import alerts, config, curated, job, night, watchlist
from frontier_feed.http import Http, HttpError, RetryPolicy, describe, retry_after_seconds
from frontier_feed.ingest import arxiv
from frontier_feed.jobstate import JobState, new_night
from frontier_feed.storage import MemoryStorage
from test_real_night import FakeBatches, FakeRefresher

CFG = config.load()
HOST = arxiv.OAI_HOST
T0 = datetime(2026, 12, 8, 2, 50, tzinfo=timezone.utc)
NIGHT = "2026-12-08"
Y = date(2026, 12, 7)                    # the night harvests yesterday's datestamps (and 2 days before)
POLICY = RetryPolicy.from_cfg(CFG["arxiv_oai"]["retry"])


def page_xml(ids: list[str], token: str | None) -> str:
    recs = "".join(
        f'<record><header><identifier>oai:arXiv.org:{i}</identifier></header><metadata>'
        f'<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>{i}</id>'
        f'<version version="v1"><date>Mon, 7 Dec 2026 10:00:00 GMT</date></version>'
        f'<title>Synthetic title {i}</title><categories>cs.LG</categories>'
        f'<abstract>A synthetic abstract long enough to pass the free abstract filter for {i}.</abstract>'
        f'</arXivRaw></metadata></record>' for i in ids)
    tok = f"<resumptionToken>{token}</resumptionToken>" if token else ""
    return f'<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>{recs}{tok}</ListRecords></OAI-PMH>'


OAI_ERR = '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="{}">x</error></OAI-PMH>'


class FakeOAI:
    """OAI-PMH for synthetic sets: every (set, day) has two pages; tokens are `<set>|<day>|2`.
    `fail[(set, day, page)]` = how many more errors that page answers (-1: for ever), with HTTP
    status `status` (default 503); `garbled[(set, day, page)]` likewise answers a 200 whose body
    isn't XML (an HTML error page, or a cut-off body when `cut` is set)."""

    def __init__(self, sets=("cs", "physics", "eess", "q-bio", "stat")):
        self.sets = sets
        self.fail: dict[tuple, int] = {}
        self.bad_tokens: set[str] = set()
        self.requests: list[dict] = []
        self.retry_after: str | None = None
        self.status = 503
        self.garbled: dict[tuple, int] = {}
        self.cut = False

    def ids(self, s, day, page):
        return [f"2612.{abs(hash((s, day))) % 9000 + 1000}{page}{k}" for k in range(2)]

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.requests.append(q)
        if "resumptionToken" in q:
            if q["resumptionToken"] in self.bad_tokens:
                return httpx.Response(200, text=OAI_ERR.format("badResumptionToken"))
            s, day, page = q["resumptionToken"].split("|")
            page = int(page)
        else:
            assert q["from"] == q["until"]               # one datestamp day per unit
            s, day, page = q["set"], q["from"], 1
        n = self.fail.get((s, day, page), 0)
        if n:
            self.fail[(s, day, page)] = n - 1 if n > 0 else n
            h = {"Retry-After": self.retry_after} if self.retry_after else {}
            return httpx.Response(self.status, text="first byte timeout", headers=h)
        body = page_xml(self.ids(s, day, page), f"{s}|{day}|2" if page == 1 else None)
        n = self.garbled.get((s, day, page), 0)
        if n:
            self.garbled[(s, day, page)] = n - 1 if n > 0 else n
            body = body[: len(body) // 2] if self.cut else "<html><body>Service unavailable</body>"
        return httpx.Response(200, text=body)


def make_http(oai: FakeOAI, sleeps: list | None = None) -> Http:
    return Http(policies={HOST: POLICY}, transport=httpx.MockTransport(oai.handler),
                sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


class DictStore:
    """arxiv.UnitStore in memory, as plain dicts (what the job bucket holds)."""

    def __init__(self):
        self.progress, self.records = {}, {}

    def load(self):
        import copy
        return copy.deepcopy(self.progress)

    def save(self, progress):
        import copy
        self.progress = copy.deepcopy(progress)

    def load_records(self, unit):
        return list(self.records.get(unit, []))

    def save_records(self, unit, records):
        self.records[unit] = list(records)


def harvest(http, store, sets=("cs",), days=(Y,), today=date(2026, 12, 8)):
    return arxiv.harvest_units(http, list(sets), list(days), Y - timedelta(days=10), Y, store, today=today)


# ---- 1. a 503 storm on one page recovers ------------------------------------------------------
def test_503_storm_on_one_page_recovers_within_the_arxiv_policy():
    """Six 503s in a row on page 2: the old client (5 retries) gave up and the night failed; the
    arXiv policy (config arxiv_oai.retry) waits them out with its longer backoff."""
    oai, sleeps, store = FakeOAI(), [], DictStore()
    oai.fail[("cs", Y.isoformat(), 2)] = 6
    progress = harvest(make_http(oai, sleeps), store)
    u = progress["units"][f"cs/{Y}"]
    assert u["status"] == "done" and u["pages"] == 2 and u["failed_runs"] == 0
    assert len(store.records[f"cs/{Y}"]) == 4                    # both pages' papers
    retry_sleeps = [s for s in sleeps if s >= 5]                   # (3.1 s pacing gaps aside)
    assert retry_sleeps == [10, 20, 40, 80, 120, 120]


def test_retry_after_is_honoured_and_capped():
    oai, sleeps = FakeOAI(), []
    oai.fail[("cs", Y.isoformat(), 1)] = 1
    oai.retry_after = "200"
    harvest(make_http(oai, sleeps), DictStore())
    assert 200 in sleeps
    assert retry_after_seconds("9999") == 9999 and retry_after_seconds("junk") is None
    when = datetime(2026, 12, 8, 3, 0, 30, tzinfo=timezone.utc)
    assert retry_after_seconds("Tue, 08 Dec 2026 03:00:30 GMT", now=when - timedelta(seconds=30)) == 30
    oai.fail[("cs", Y.isoformat(), 1)], oai.retry_after, sleeps[:] = 1, "9999", []
    harvest(make_http(oai, sleeps), DictStore())
    assert max(sleeps) == POLICY.retry_after_max_s


def test_a_spent_time_budget_stops_retry_sleeps():
    oai = FakeOAI()
    oai.fail[("cs", Y.isoformat(), 1)] = -1
    import time
    h = make_http(oai)
    with pytest.raises(HttpError):
        h.get(arxiv.OAI, params={"verb": "ListRecords", "set": "cs", "from": Y.isoformat(), "until": Y.isoformat()},
              give_up_at=time.monotonic() + 15)
    assert h.calls[HOST] == 2                    # 10 s wait fits, the 20 s one doesn't


# ---- 2. resume from a saved token on the next run ---------------------------------------------
def test_next_run_resumes_from_the_saved_token():
    oai, store = FakeOAI(), DictStore()
    oai.fail[("cs", Y.isoformat(), 2)] = -1                         # page 2 down for the whole run
    p1 = harvest(make_http(oai), store)
    u = p1["units"][f"cs/{Y}"]
    assert u["status"] == "pending" and u["token"] == f"cs|{Y}|2" and u["failed_runs"] == 1
    assert u["last_error"] == "HttpError:503@oaipmh.arxiv.org"
    assert len(store.records[f"cs/{Y}"]) == 2                       # page 1 kept
    oai.fail.clear()
    oai.requests.clear()
    p2 = harvest(make_http(oai), store)                             # the next collect run, same day
    assert oai.requests == [{"verb": "ListRecords", "resumptionToken": f"cs|{Y}|2"}]   # page 1 not re-fetched
    assert p2["units"][f"cs/{Y}"]["status"] == "done" and len(store.records[f"cs/{Y}"]) == 4


def test_done_units_are_not_fetched_again():
    oai, store = FakeOAI(), DictStore()
    harvest(make_http(oai), store)
    oai.requests.clear()
    harvest(make_http(oai), store)
    assert oai.requests == []


# ---- 3. an expired token falls back to restarting the unit ------------------------------------
def test_token_from_an_earlier_day_restarts_the_unit():
    """arXiv tokens expire daily (help/oa): a token saved yesterday isn't sent; the day restarts."""
    oai, store = FakeOAI(), DictStore()
    oai.fail[("cs", Y.isoformat(), 2)] = -1
    harvest(make_http(oai), store, today=date(2026, 12, 8))
    oai.fail.clear()
    oai.requests.clear()
    p = harvest(make_http(oai), store, today=date(2026, 12, 9))
    assert "resumptionToken" not in oai.requests[0] and oai.requests[0]["from"] == Y.isoformat()
    u = p["units"][f"cs/{Y}"]
    assert u["status"] == "done" and u["restarts"] == 1
    assert len(store.records[f"cs/{Y}"]) == 4                       # no duplicates from the old page 1


def test_bad_resumption_token_restarts_the_unit():
    oai, store = FakeOAI(), DictStore()
    oai.fail[("cs", Y.isoformat(), 2)] = -1
    harvest(make_http(oai), store)
    oai.fail.clear()
    oai.bad_tokens.add(f"cs|{Y}|2")                                  # the server dropped it
    oai.requests.clear()
    p = harvest(make_http(oai), store)
    assert "resumptionToken" in oai.requests[0] and oai.requests[1]["from"] == Y.isoformat()
    # the fresh page 1 hands out the same token, still refused: the unit fails this run, no loop
    assert p["units"][f"cs/{Y}"]["last_error"] == "OaiError:badResumptionToken"
    oai.bad_tokens.clear()
    p = harvest(make_http(oai), store)
    assert p["units"][f"cs/{Y}"]["status"] == "done" and len(store.records[f"cs/{Y}"]) == 4


# ---- the night: transient errors wait, a dead set is given up ---------------------------------
class FakeOA:
    cost_usd = 0.0

    def topics_for_arxiv(self, ids):
        return {}

    def works(self, f):
        return []


@pytest.fixture
def world(monkeypatch):
    s, batches, opened, clock = MemoryStorage(), FakeBatches(), [], {"now": T0}
    oai = FakeOAI()
    real_ingest = night.ingest
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append((t, b)) or t)
    monkeypatch.setattr(alerts, "close_issues", lambda prefix, comment: 0)
    monkeypatch.setattr(curated, "signals", lambda *a, **k: ([], Counter()))
    monkeypatch.setattr(curated, "attach", lambda m, refs, *a: (m, Counter()))
    monkeypatch.setattr(night, "ingest", lambda cfg, nd, arxiv_source=None, **k: real_ingest(
        cfg, nd, http=make_http(oai), oa=FakeOA(), arxiv_source=arxiv_source))
    monkeypatch.setattr(night, "anthropic_client", lambda: NS(messages=NS(batches=batches)))
    monkeypatch.setattr(watchlist, "default_refresher", FakeRefresher)
    monkeypatch.delenv("FF_SCHEDULE", raising=False)
    monkeypatch.delenv("FF_RUN_STARTED", raising=False)
    return NS(s=s, batches=batches, opened=opened, clock=clock, oai=oai)


def _night(s):
    return s.get_json("job", f"nights/{NIGHT}.json")[0]


def _sent_ids(world):
    reqs = [r for b in world.batches.created.values() for r in b]
    cands = world.s.get_json("job", f"nights/{NIGHT}/candidates.json")[0]
    return {cands[r["custom_id"]]["arxiv_id"] for r in reqs if r["custom_id"] in cands}


def test_a_transient_arxiv_outage_waits_for_the_next_collect_instead_of_failing_the_night(world):
    """The 17 Dec night: cs page 2 down during the submit run. Now the stage waits (no failure
    counted), the next collect resumes from the saved token, and the night completes in full."""
    world.oai.fail[("cs", Y.isoformat(), 2)] = -1
    assert job.main(["submit"]) == 0
    n = _night(world.s)
    tri = n["stages"][0]
    assert tri["status"] == "pending" and not tri.get("failures") and not n["closed"]
    assert tri["note"] == "arxiv harvest: 1 of 15 units left"
    assert world.batches.created == {}
    world.oai.fail.clear()
    world.clock["now"] = T0 + timedelta(hours=1)
    assert job.main(["collect"]) == 0                                # resumes, submits the batch
    assert list(world.batches.created) == ["msgbatch_1"]
    assert {f"2612.{abs(hash(('cs', Y.isoformat()))) % 9000 + 1000}2{k}" for k in range(2)} <= _sent_ids(world)
    world.clock["now"] = T0 + timedelta(hours=2)
    assert job.main(["collect"]) == 0
    n = _night(world.s)
    assert n["closed"] and n["close_reason"] == "complete" and n.get("published")
    assert world.opened == []
    log = world.s.get_json("job", "runlog/2026-12.json")[0]
    assert any("triage: waiting (arxiv harvest: 1 of 15 units left)" in e for e in log["runs"][0]["events"])


def test_one_set_failing_for_good_is_given_up_and_the_night_still_publishes_with_an_alert(world):
    world.oai.fail.update({("cs", (Y - timedelta(days=i)).isoformat(), 1): -1 for i in range(3)})
    runs = CFG["arxiv_oai"]["max_unit_failed_runs"]
    assert job.main(["submit"]) == 0
    for h in range(1, runs):
        world.clock["now"] = T0 + timedelta(hours=h)
        assert job.main(["collect"]) == 0                            # never a failed run
        assert world.batches.created == {} if h < runs - 1 else True
    n = _night(world.s)
    tri = n["stages"][0]
    assert tri["status"] == "submitted" and not tri.get("failures")
    assert tri["counts"]["source_failed:arxiv:cs"] == 1
    assert tri["note"] == "source arxiv:cs failed (HttpError:503@oaipmh.arxiv.org)"
    sent = _sent_ids(world)
    assert sent and not any(i.startswith(f"2612.{abs(hash(('cs', Y.isoformat()))) % 9000 + 1000}") for i in sent)
    (title, body), = world.opened
    assert title == f"Source failed: arXiv ({NIGHT})" and "HttpError:503@oaipmh.arxiv.org" in body
    assert "arxiv:cs" in body and "?" not in body                    # no URL params
    world.clock["now"] = T0 + timedelta(hours=runs)
    assert job.main(["collect"]) == 0
    n = _night(world.s)
    assert n["closed"] and n["close_reason"] == "complete" and n["published"]["key"]
    log = world.s.get_json("job", "runlog/2026-12.json")[0]
    events = [e for r in log["runs"] for e in r["events"]]
    assert any("source arxiv:cs failed (HttpError:503@oaipmh.arxiv.org)" in e for e in events)
    # status.json names the source and a reason category, never the error text or host (#60)
    status = world.s.get_json("cards", "status.json")[0]
    assert status["last_night"]["sources_failed"] == [{"name": "arxiv:cs", "reason": "server_error"}]
    assert "oaipmh" not in json.dumps(status) and "HttpError" not in json.dumps(status)


def test_units_still_open_near_the_deadline_are_given_up():
    s, store = MemoryStorage(), None
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)
    store = night.HarvestStore(s, nt)
    oai = FakeOAI()
    oai.fail[("stat", Y.isoformat(), 1)] = -1
    late = T0 + timedelta(hours=CFG["job"]["deadline_hours"] - CFG["arxiv_oai"]["give_up_hours_before_deadline"])
    src = night.ResumableArxiv(store, CFG, nt, late)
    got = src(make_http(oai))                                        # first failure, but no time left
    assert src.failed == {"stat": "HttpError:503@oaipmh.arxiv.org"} and len(got) == 14 * 4
    early = night.ResumableArxiv(night.HarvestStore(s, {**nt, "night": "2026-12-09"}), CFG,
                                 {**nt, "night": "2026-12-09"}, T0)
    with pytest.raises(night.HarvestPending):
        early(make_http(oai))


# ---- 4. the status code and host reach the failure line and the alert ------------------------
def test_status_and_host_appear_in_the_failure_text(monkeypatch, capsys):
    e = HttpError("HTTP 503: https://oaipmh.arxiv.org/oai?verb=ListRecords&resumptionToken=abc",
                  status=503, host=HOST)
    assert describe(e) == "HttpError:503@oaipmh.arxiv.org"
    assert describe(HttpError("x", host=HOST, kind="ReadTimeout")) == "HttpError:ReadTimeout@oaipmh.arxiv.org"
    assert describe(KeyError("card text")) == "KeyError"
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(b))
    job._report_failure("submit", T0, e)
    err = capsys.readouterr().err
    assert "submit run failed: HttpError:503@oaipmh.arxiv.org" in err and "resumptionToken" not in err
    assert "HttpError:503@oaipmh.arxiv.org" in opened[0] and "resumptionToken" not in opened[0]


def test_a_raising_stage_records_status_and_host_on_the_night(monkeypatch):
    s = MemoryStorage()
    js = JobState(s)

    class Boom:
        name, final = "triage", False

        def start(self, n, st, now):
            raise HttpError("HTTP 503: x", status=503, host="api.openalex.org")

        def check(self, n, st, now):
            return True
    monkeypatch.setattr(job, "stages", lambda *a: [Boom()])
    js.create_night(new_night(NIGHT, [Boom()], T0, 10, False))
    with pytest.raises(job.StageFailed) as ex:
        job._advance_one(js, CFG, NIGHT, T0)
    assert "triage: failed (HttpError:503@api.openalex.org), attempt 1" in " ".join(ex.value.events)
    assert _night(s)["stages"][0]["last_error"] == "HttpError:503@api.openalex.org"
    # triage gets more attempts than other stages (config job.stage_max_failures), still bounded
    for i in range(2, CFG["job"]["stage_max_failures"]["triage"] + 1):
        with pytest.raises(job.StageFailed):
            job._advance_one(js, CFG, NIGHT, T0 + timedelta(hours=i))
        assert _night(s)["closed"] == (i == CFG["job"]["stage_max_failures"]["triage"])


# ---- #78 review hardening --------------------------------------------------------------------
@pytest.mark.parametrize("cut", [False, True])
def test_a_200_that_isnt_xml_counts_a_failed_run_instead_of_raising(cut):
    """A 200 whose body is an HTML page or cut off: ParseError used to escape the harvest."""
    oai, store = FakeOAI(), DictStore()
    oai.cut = cut
    oai.garbled[("cs", Y.isoformat(), 2)] = 1
    p = harvest(make_http(oai), store, sets=("cs", "physics"))
    u = p["units"][f"cs/{Y}"]
    assert u["status"] == "pending" and u["failed_runs"] == 1 and u["last_error"] == "ParseError"
    assert p["units"][f"physics/{Y}"]["status"] == "done"         # the next unit still ran
    p = harvest(make_http(oai), store, sets=("cs", "physics"))
    assert p["units"][f"cs/{Y}"]["status"] == "done" and len(store.records[f"cs/{Y}"]) == 4


def test_a_token_that_keeps_failing_is_dropped_and_the_day_restarts():
    """A token page answering 5xx run after run: after arxiv_oai.token_max_failed_runs runs the
    token is dropped, so the next run restarts the day instead of resending it until give-up."""
    n = CFG["arxiv_oai"]["token_max_failed_runs"]
    oai, store = FakeOAI(), DictStore()
    oai.fail[("cs", Y.isoformat(), 2)] = -1

    def run():
        return arxiv.harvest_units(make_http(oai), ["cs"], [Y], Y - timedelta(days=10), Y, store,
                                   today=date(2026, 12, 8), token_max_failed_runs=n)
    for i in range(1, n):
        u = run()["units"][f"cs/{Y}"]
        assert u["token"] == f"cs|{Y}|2"                 # a one-off failure still resumes from the token
    u = run()["units"][f"cs/{Y}"]
    assert u["token"] is None and u["restarts"] == 1 and u["status"] == "pending"
    assert len(store.records[f"cs/{Y}"]) == 2           # page 1 kept until a restart replaces it
    oai.fail.clear()
    oai.requests.clear()
    u = run()["units"][f"cs/{Y}"]
    assert "resumptionToken" not in oai.requests[0] and oai.requests[0]["from"] == Y.isoformat()
    assert u["status"] == "done" and len(store.records[f"cs/{Y}"]) == 4    # no duplicates


def test_a_4xx_on_a_token_drops_it_at_once():
    oai, store = FakeOAI(), DictStore()
    oai.status = 400
    oai.fail[("cs", Y.isoformat(), 2)] = 1
    u = harvest(make_http(oai), store)["units"][f"cs/{Y}"]
    assert u["token"] is None and u["restarts"] == 1 and u["last_error"] == "HttpError:400@oaipmh.arxiv.org"
    oai.requests.clear()
    harvest(make_http(oai), store)
    assert "resumptionToken" not in oai.requests[0]


def test_a_failed_unit_keeps_its_partial_pages():
    s = MemoryStorage()
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)
    oai = FakeOAI()
    oai.fail[("cs", Y.isoformat(), 2)] = -1
    late = T0 + timedelta(hours=CFG["job"]["deadline_hours"] - CFG["arxiv_oai"]["give_up_hours_before_deadline"])
    src = night.ResumableArxiv(night.HarvestStore(s, nt), CFG, nt, late, owner="run-a")
    got = src(make_http(oai))
    assert src.failed == {"cs": "HttpError:503@oaipmh.arxiv.org"}
    page1 = {f"2612.{abs(hash(('cs', Y.isoformat()))) % 9000 + 1000}1{k}" for k in range(2)}
    page2 = {f"2612.{abs(hash(('cs', Y.isoformat()))) % 9000 + 1000}2{k}" for k in range(2)}
    ids = {c.arxiv_id for c in got}
    assert page1 <= ids and not (page2 & ids)


def test_http_errors_and_retry_logs_carry_no_url_params(caplog):
    """The resumptionToken (and any query) stays out of HttpError messages and retry log lines."""
    import logging
    oai = FakeOAI()
    oai.fail[("cs", Y.isoformat(), 2)] = -1
    caplog.set_level(logging.INFO)
    with pytest.raises(HttpError) as ex:
        make_http(oai).get(arxiv.OAI, params={"verb": "ListRecords", "resumptionToken": f"cs|{Y}|2"})
    assert str(ex.value) == "HTTP 503: oaipmh.arxiv.org/oai"
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.startswith("retry oaipmh.arxiv.org after 503") for line in lines)
    for line in lines + [str(ex.value)]:
        assert "resumptionToken" not in line and "?" not in line and "verb" not in line and "cs|" not in line


def test_tests_have_a_global_timeout(pytestconfig):
    """pytest-timeout is installed with a global timeout, so a loop regression fails, not hangs."""
    assert pytestconfig.pluginmanager.hasplugin("timeout")
    assert 0 < float(pytestconfig.getini("timeout")) <= 300


# ---- one harvest per night: the lease -------------------------------------------------------
def test_a_live_lease_makes_a_second_run_wait_without_touching_arxiv():
    s, oai = MemoryStorage(), FakeOAI()
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)
    ttl = timedelta(minutes=CFG["arxiv_oai"]["lease_minutes"])
    a = night.HarvestStore(s, nt)
    assert a.acquire("run-a", T0, ttl)                               # run A is harvesting
    b = night.ResumableArxiv(night.HarvestStore(s, nt), CFG, nt, T0, wall=lambda: T0 + timedelta(minutes=5),
                             owner="run-b")
    with pytest.raises(night.HarvestPending) as ex:
        b(make_http(oai))
    assert ex.value.busy and ex.value.note() == "arxiv harvest: another run is harvesting this night"
    assert oai.requests == [] and s.get_json("job", f"nights/{NIGHT}/arxiv/progress.json")[0] is None
    # A's lease expires (it crashed): B takes it over, harvests, and releases it
    b.wall = lambda: T0 + ttl + timedelta(seconds=1)
    assert len(b(make_http(oai))) == 15 * 4
    lease = s.get_json("job", f"nights/{NIGHT}/arxiv/lease.json")[0]
    assert lease["owner"] is None
    assert night.HarvestStore(s, nt).acquire("run-c", T0 + ttl + timedelta(minutes=1), ttl)   # free again


def test_a_released_lease_lets_the_next_run_in_at_once():
    s = MemoryStorage()
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)
    ttl = timedelta(minutes=20)
    a = night.HarvestStore(s, nt)
    assert a.acquire("run-a", T0, ttl)
    a.release(T0 + timedelta(minutes=1))
    assert night.HarvestStore(s, nt).acquire("run-b", T0 + timedelta(minutes=2), ttl)


def test_two_runs_racing_for_the_lease_cannot_both_win():
    """Both read the lease before either writes: the conditional put lets only one in, whether the
    lease is new (If-None-Match) or an expired one being taken over (If-Match on the etag read)."""
    ttl = timedelta(minutes=20)
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)

    class Racy(MemoryStorage):
        """Lets run C write the lease between run B's read and B's put."""
        rival = None

        def get_json(self, role, key):
            out = super().get_json(role, key)
            if key.endswith("lease.json") and self.rival:
                rival, self.rival = self.rival, None
                assert rival()
            return out

    for expired_lease in (False, True):
        s = Racy()
        if expired_lease:
            assert night.HarvestStore(s, nt).acquire("run-a", T0 - 2 * ttl, ttl)
        s.rival = lambda s=s: night.HarvestStore(s, nt).acquire("run-c", T0, ttl)
        assert not night.HarvestStore(s, nt).acquire("run-b", T0, ttl)
        assert s.get_json("job", f"nights/{NIGHT}/arxiv/lease.json")[0]["owner"] == "run-c"


def test_overlapping_submit_and_collect_runs_harvest_once(world, monkeypatch):
    """A run that finds another run's live lease waits (no failure, no arXiv requests)."""
    real = night.ResumableArxiv.__call__
    held = {}

    def other_run_holds_it(self, http):
        if not held:                                 # the other run took the lease just before us
            held["ok"] = self.store.acquire("other-run", self.wall(), timedelta(minutes=20))
        return real(self, http)
    monkeypatch.setattr(night.ResumableArxiv, "__call__", other_run_holds_it)
    assert job.main(["submit"]) == 0
    tri = _night(world.s)["stages"][0]
    assert held["ok"] and tri["status"] == "pending" and not tri.get("failures")
    assert tri["note"] == "arxiv harvest: another run is harvesting this night"
    assert world.oai.requests == [] and world.batches.created == {}


def test_lease_outlasts_one_harvest():
    ao = CFG["arxiv_oai"]
    assert ao["lease_minutes"] >= ao["run_budget_minutes"] + 5


# ---- the deadline passes with arXiv units still open ------------------------------------------
def test_deadline_with_open_arxiv_units_records_and_alerts_source_failed(world):
    """A late submit: cs keeps failing, and the next run comes after the deadline. The triage stage
    is skipped there; the night must still say why (Source failed: arXiv), not only 'no cards'."""
    world.oai.fail.update({("cs", (Y - timedelta(days=i)).isoformat(), 1): -1 for i in range(3)})
    assert job.main(["submit"]) == 0
    assert world.opened == []
    world.clock["now"] = T0 + timedelta(hours=CFG["job"]["deadline_hours"], minutes=5)
    assert job.main(["collect"]) == 0
    n = _night(world.s)
    tri = n["stages"][0]
    assert n["closed"] and n["close_reason"] == "deadline" and tri["status"] == "skipped"
    assert tri["counts"]["source_failed:arxiv:cs"] == 1
    assert tri["note"] == "source arxiv:cs failed (HttpError:503@oaipmh.arxiv.org)"
    (title, body), = [o for o in world.opened if o[0].startswith("Source failed")]
    assert title == f"Source failed: arXiv ({NIGHT})" and "deadline" in body and "?" not in body
    log = world.s.get_json("job", "runlog/2026-12.json")[0]
    events = [e for r in log["runs"] for e in r["events"]]
    assert any("triage: skipped at the deadline (source arxiv:cs failed (HttpError:503@oaipmh.arxiv.org))" in e
               for e in events)
    status = world.s.get_json("cards", "status.json")[0]
    assert status["last_night"]["sources_failed"] == [{"name": "arxiv:cs", "reason": "server_error"}]


def test_deadline_before_the_harvest_reached_some_units_names_them_not_reached():
    s = MemoryStorage()
    nt = new_night(NIGHT, [], T0, CFG["job"]["deadline_hours"], False)
    store = night.HarvestStore(s, nt)
    p = {"units": {f"{x}/{(Y - timedelta(days=i)).isoformat()}": {**arxiv.new_unit(), "status": "done"}
                   for x in CFG["scope"]["arxiv_sets"] if x != "stat" for i in range(3)}}
    store.save(p)
    src = night.ResumableArxiv(store, CFG, nt, T0 + timedelta(hours=20), owner="x")
    assert src.give_up_at_deadline() == {"stat": "not_reached"}
    assert sum(u["status"] == "failed" for u in store.load()["units"].values()) == 3
