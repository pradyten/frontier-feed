"""Tests for scripts/make_setup_qr.py and scripts/upload_dev_bundles.py (#58), with fakes only:
no network, no real keys, no QR library needed."""
import importlib.util
import io
import json
import os
import sys
from datetime import date
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "android/core/model/src/test/resources/setup_code_vectors.json"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


qr = _load("make_setup_qr")
up = _load("upload_dev_bundles")

ACCOUNT = "0123456789abcdef0123456789abcdef"
CARDS_KEY = "0000000000000000000000000000c0de"
SYNC_KEY = "00000000000000000000000000005c0d"
CARDS_SECRET = "1" * 64
SYNC_SECRET = "2" * 64
TODAY = date(2026, 12, 17)


def client_error(status: int, code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "op")


class FakeR2:
    """Buckets in memory; tokens scoped by key id to buckets, read-only or read-write."""

    def __init__(self):
        self.tokens = {CARDS_KEY: ({"ff-cards-dev"}, False), SYNC_KEY: ({"ff-sync-dev"}, True)}
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple] = []
        self.unreachable = False
        self.known_buckets = {"ff-cards-dev", "ff-sync-dev"}

    def factory(self, endpoint_url, key_id, secret):
        assert endpoint_url == f"https://{ACCOUNT}.r2.cloudflarestorage.com"
        return FakeClient(self, key_id)


class FakeBody:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeClient:
    def __init__(self, r2: FakeR2, key_id: str):
        self.r2, self.key_id = r2, key_id

    def _check(self, op, bucket, write):
        self.r2.calls.append((op, self.key_id, bucket))
        if self.r2.unreachable:
            raise EndpointConnectionError(endpoint_url="https://example.invalid")
        buckets, can_write = self.r2.tokens.get(self.key_id, (set(), False))
        if bucket not in buckets or (write and not can_write):
            raise client_error(403, "AccessDenied")
        if bucket not in self.r2.known_buckets:
            raise client_error(404, "NoSuchBucket")

    def get_object(self, Bucket, Key):
        self._check("get", Bucket, False)
        if (Bucket, Key) not in self.r2.objects:
            raise client_error(404, "NoSuchKey")
        return {"Body": FakeBody(self.r2.objects[(Bucket, Key)])}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self._check("put", Bucket, True)
        self.r2.objects[(Bucket, Key)] = Body
        return {"ETag": '"e"'}

    def delete_object(self, Bucket, Key):
        self._check("delete", Bucket, True)
        self.r2.objects.pop((Bucket, Key), None)


def tokens(cards_bucket="ff-cards-dev", sync_bucket="ff-sync-dev"):
    return qr.Token(cards_bucket, CARDS_KEY, CARDS_SECRET), qr.Token(sync_bucket, SYNC_KEY, SYNC_SECRET)


# ---- the code -----------------------------------------------------------------------------------
def test_codes_match_the_shared_vectors_the_phone_parses():
    v = json.loads(VECTORS.read_text())
    assert v["valid"]
    for case in v["valid"]:
        code = qr.build_code(case["account"], qr.Token(*case["cards"]), qr.Token(*case["sync"]),
                             date.fromisoformat(case["expires"]))
        assert code == case["code"], case["name"]


def test_validation_mirrors_the_phone():
    cards, sync = tokens()
    qr.validate(ACCOUNT, cards, sync, date(2027, 12, 17), TODAY)
    bad = [
        ("ABCDEF" + ACCOUNT[6:], cards, sync, date(2027, 1, 1)),
        (ACCOUNT, qr.Token("ff-cards-dev", "short", CARDS_SECRET), sync, date(2027, 1, 1)),
        (ACCOUNT, cards, qr.Token("ff-sync-dev", SYNC_KEY, "tooshort"), date(2027, 1, 1)),
        (ACCOUNT, cards, qr.Token("ff-cards-dev", SYNC_KEY, SYNC_SECRET), date(2027, 1, 1)),
        (ACCOUNT, cards, sync, TODAY),
    ]
    for args in bad:
        with pytest.raises(qr.InputError) as e:
            qr.validate(*args, TODAY)
        assert CARDS_SECRET not in str(e.value) and SYNC_SECRET not in str(e.value)


def test_token_repr_hides_the_secret():
    cards, _ = tokens()
    assert CARDS_SECRET not in repr(cards)
    assert CARDS_KEY not in repr(cards)


# ---- the checks ---------------------------------------------------------------------------------
def statuses(results):
    return [r.status for r in results]


def test_correctly_scoped_tokens_pass_and_leave_no_probe():
    r2 = FakeR2()
    results = qr.run_checks(ACCOUNT, *tokens(), make_client=r2.factory, probe_id="t")
    assert statuses(results) == ["passed"] * 4
    assert r2.objects == {}
    assert ("put", CARDS_KEY, "ff-cards-dev") in r2.calls   # the read-only check really tried


def test_cards_token_that_can_write_fails_and_its_probe_is_deleted():
    r2 = FakeR2()
    r2.tokens[CARDS_KEY] = ({"ff-cards-dev"}, True)
    results = qr.run_checks(ACCOUNT, *tokens(), make_client=r2.factory, probe_id="t")
    assert results[2].status == "failed" and "Object Read only" in results[2].detail
    assert r2.objects == {}


def test_token_reaching_the_other_bucket_fails():
    r2 = FakeR2()
    r2.tokens[SYNC_KEY] = ({"ff-sync-dev", "ff-cards-dev"}, True)
    results = qr.run_checks(ACCOUNT, *tokens(), make_client=r2.factory, probe_id="t")
    assert statuses(results)[:3] == ["passed"] * 3
    assert results[3].status == "failed"


def test_refused_and_missing_bucket():
    r2 = FakeR2()
    del r2.tokens[CARDS_KEY]
    results = qr.run_checks(ACCOUNT, *tokens(), make_client=r2.factory, probe_id="t")
    assert results[0].status == "failed" and "refused" in results[0].detail

    r2 = FakeR2()
    r2.tokens[SYNC_KEY] = ({"ff-sync-typo"}, True)
    results = qr.run_checks(ACCOUNT, *tokens(sync_bucket="ff-sync-typo"), make_client=r2.factory, probe_id="t")
    assert results[1].status == "failed" and "doesn't exist" in results[1].detail


def test_unreachable_r2_skips_the_rest():
    r2 = FakeR2()
    r2.unreachable = True
    results = qr.run_checks(ACCOUNT, *tokens(), make_client=r2.factory, probe_id="t")
    assert statuses(results) == ["failed", "skipped", "skipped", "skipped"]


# ---- the whole run ------------------------------------------------------------------------------
def answers():
    it = iter([ACCOUNT, CARDS_KEY, CARDS_SECRET, SYNC_KEY, SYNC_SECRET])
    return lambda prompt: next(it)


def test_main_shows_the_qr_only_after_checks_and_never_prints_secrets():
    r2, out, shown = FakeR2(), io.StringIO(), []
    rc = qr.main(["--dev", "--expires", "2027-12-17"], ask=answers(), make_client=r2.factory,
                 show=lambda code, terminal: shown.append(code), today=TODAY, out=out)
    assert rc == 0
    assert len(shown) == 1 and json.loads(shown[0])["c"][0] == "ff-cards-dev"
    text = out.getvalue()
    for s in (CARDS_SECRET, SYNC_SECRET, CARDS_KEY, SYNC_KEY, ACCOUNT):
        assert s not in text


def test_main_makes_no_qr_when_a_check_fails():
    r2, out, shown = FakeR2(), io.StringIO(), []
    r2.tokens[CARDS_KEY] = ({"ff-cards-dev"}, True)
    rc = qr.main(["--dev"], ask=answers(), make_client=r2.factory,
                 show=lambda code, terminal: shown.append(code), today=TODAY, out=out)
    assert rc == 1 and shown == []
    assert "no QR code was made" in out.getvalue()


def test_main_stops_on_bad_input_before_any_r2_call():
    r2, out = FakeR2(), io.StringIO()
    rc = qr.main(["--dev", "--expires", "2026-12-01"], ask=answers(), make_client=r2.factory,
                 show=lambda *a: pytest.fail("no QR"), today=TODAY, out=out)
    assert rc == 2 and r2.calls == []


class FakeQR:
    def __init__(self):
        self.saved_to = None

    def save(self, path, **kw):
        self.saved_to = path
        Path(path).write_bytes(b"png")

    def terminal(self, out, compact):
        out.write("QR\n")


def test_qr_image_is_in_the_temp_folder_and_deleted_even_on_ctrl_c():
    fake = FakeQR()
    opened = []

    def wait(prompt):
        assert Path(fake.saved_to).exists()
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        qr.show_qr("code", terminal=False, make_qr=lambda c: fake, opener=opened.append, wait=wait, out=io.StringIO())
    assert opened == [fake.saved_to]
    assert not qr._inside_repo(Path(fake.saved_to))
    assert not os.path.exists(fake.saved_to)


def test_terminal_mode_writes_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(qr.tempfile, "mkstemp", lambda **kw: pytest.fail("no temp file in terminal mode"))
    out = io.StringIO()
    qr.show_qr("code", terminal=True, make_qr=lambda c: FakeQR(), wait=lambda p: "", out=out)
    assert "QR" in out.getvalue()


def test_real_qr_library_fits_a_code_if_installed():
    segno = pytest.importorskip("segno")
    code = json.loads(VECTORS.read_text())["valid"][0]["code"]
    q = segno.make(code, error="m", micro=False)
    assert q.version <= 15     # measured in the plan: version 13 for a ~300-character code


# ---- upload_dev_bundles ---------------------------------------------------------------------------
def test_dev_bundles_validate_against_the_card_schema():
    from frontier_feed import bundle
    example = json.loads(up.EXAMPLE.read_text())
    planned = up.plan(example, TODAY, nights=3, per_night=2, bad=1)
    assert [k for k, _, _ in planned] == ["bundles/2026-12-15.json", "bundles/2026-12-16.json", "bundles/2026-12-17.json"]
    ids = set()
    for key, b, good in planned:
        broken = [c for c in b["cards"] if not c["id"].startswith("c1-")]
        if key.endswith("12-16.json"):
            assert len(broken) == 1
            b = dict(b, cards=[c for c in b["cards"] if c not in broken])
        assert not list(bundle._validator().iter_errors(b)), key
        ids |= {c["id"] for c in b["cards"]}
    assert len(ids) == 6


def test_index_merge_matches_the_jobs_format():
    index = {"bundles": [{"date": "2026-12-10", "key": "bundles/2026-12-10.json", "cards": 4},
                         {"date": "2026-12-17", "key": "bundles/2026-12-17.json", "cards": 9}]}
    merged = up.merge_index(index, [("bundles/2026-12-17.json", 3), ("bundles/2026-12-16.json", 3)])
    assert [x["date"] for x in merged["bundles"]] == ["2026-12-10", "2026-12-16", "2026-12-17"]
    assert merged["bundles"][-1] == {"date": "2026-12-17", "key": "bundles/2026-12-17.json", "cards": 3}


def test_upload_only_to_dev_buckets_and_merges_the_index():
    out = io.StringIO()
    assert up.main(["--bucket", "ff-cards"], ask=lambda p: pytest.fail("no prompt"), out=out) == 2

    r2 = FakeR2()
    r2.tokens[CARDS_KEY] = ({"ff-cards-dev"}, True)
    r2.objects[("ff-cards-dev", "index.json")] = json.dumps(
        {"bundles": [{"date": "2026-12-01", "key": "bundles/2026-12-01.json", "cards": 1}]}).encode()
    it = iter([ACCOUNT, CARDS_KEY, CARDS_SECRET])
    rc = up.main(["--nights", "2"], ask=lambda p: next(it), make_client=r2.factory, today=TODAY, out=out)
    assert rc == 0
    index = json.loads(r2.objects[("ff-cards-dev", "index.json")])
    assert [x["date"] for x in index["bundles"]] == ["2026-12-01", "2026-12-16", "2026-12-17"]
    assert ("ff-cards-dev", "bundles/2026-12-17.json") in r2.objects
    assert CARDS_SECRET not in out.getvalue()


def test_upload_dry_run_needs_no_credentials():
    out = io.StringIO()
    assert up.main(["--dry-run", "--bad", "2"], ask=lambda p: pytest.fail("no prompt"), today=TODAY, out=out) == 0
    assert "2 broken" in out.getvalue()
