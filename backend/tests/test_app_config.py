"""Contract test: cards/app-config.json (#59) matches schemas/app-config.schema.json, takes every value
from config/pipeline.yaml, and is written next to the night's bundle."""

import copy
from datetime import datetime, timedelta, timezone

import pytest

from frontier_feed import app_config, config, job, jobstate
from frontier_feed.storage import MemoryStorage

CFG = config.load()
GROUNDS = ("#FAFAF7", "#FFFFFF")      # design.md: ground and surfaces, the backgrounds text sits on


def _cfg(section, **values):
    c = copy.deepcopy(CFG)
    c["app"][section].update(values)
    return c


def test_schema_is_valid_2020_12():
    app_config._validator()                                  # check_schema raises if broken


def test_built_from_the_real_config_passes_check():
    assert app_config.check(app_config.build(CFG)) == []


def test_committed_example_matches_the_config():
    """schemas/examples/app-config.example.json is the phone's fixture; regenerate it, don't hand-edit."""
    committed = app_config.EXAMPLE_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == app_config.render(CFG), "run: python -m frontier_feed.app_config"


def test_every_value_comes_from_pipeline_yaml():
    c = copy.deepcopy(CFG)
    g = c["fields"]["active"]["pharma_health"]
    g.update(name="Renamed", share=0.5, color="#123456", text_color="#654321")
    c["app"]["gestures"]["quick_swipe_s"] = 3.5
    c["app"]["retention"]["unseen_days"] = 30
    c["app"]["figures"]["max_bytes"] = 1234
    app = app_config.build(c)
    assert {"key": "pharma_health", "name": "Renamed", "share": 0.5, "color": "#123456",
            "text_color": "#654321"} in app["groups"]
    assert (app["gestures"], app["retention"], app["figures"]) == (
        {"quick_swipe_s": 3.5}, {"unseen_days": 30, "seen_until": "next_bundle"}, {"max_bytes": 1234})
    assert [x["key"] for x in app["groups"]] == list(CFG["fields"]["active"])     # config order


def test_groups_match_the_active_fields():
    app = app_config.build(CFG)
    assert [x["name"] for x in app["groups"]] == [g["name"] for g in CFG["fields"]["active"].values()]
    health = next(x for x in app["groups"] if x["key"] == "pharma_health")
    assert health["color"] == "#B5179E"                      # owner's pick, #59 plan review


def test_missing_value_fails_loudly():
    c = copy.deepcopy(CFG)
    del c["app"]["gestures"]["quick_swipe_s"]
    with pytest.raises(KeyError):
        app_config.build(c)


def _luminance(hex_):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("group", app_config.build(CFG)["groups"], ids=lambda g: g["key"])
def test_text_colours_meet_contrast(group):
    for ground in GROUNDS:
        assert _contrast(group["text_color"], ground) >= 4.5, (group["key"], ground)


def test_expiry_matches_the_card_stage_where_configured():
    """app.unseen_days must equal cards.night.retention_days (#81) when that key exists."""
    retention = ((CFG.get("cards") or {}).get("night") or {}).get("retention_days")
    if retention is None:
        pytest.skip("cards.night.retention_days not in this config (before #81)")
    assert CFG["app"]["retention"]["unseen_days"] == retention


@pytest.mark.parametrize("mutate, expected", [
    (lambda a: a["groups"][0].update(color="#0c8da0"), "groups/0/color: pattern"),
    (lambda a: a["groups"][0].update(share=0), "groups/0/share: exclusiveMinimum"),
    (lambda a: a["groups"][0].pop("text_color"), "groups/0: required"),
    (lambda a: a["retention"].update(seen_until="session"), "retention/seen_until: enum"),
    (lambda a: a["gestures"].update(extra=1), "gestures: additionalProperties"),
    (lambda a: a.pop("figures"), "<root>: required"),
    (lambda a: a.update(schema_version="2"), "schema_version: const"),
    (lambda a: a.update(groups=[]), "groups: minItems"),
])
def test_schema_rejects(mutate, expected):
    app = app_config.build(CFG)
    mutate(app)
    assert expected in app_config.check(app)


def test_check_catches_shares_and_duplicates():
    app = app_config.build(CFG)
    app["groups"][0]["share"] = 0.5
    assert any("shares sum to" in p for p in app_config.check(app))
    app = app_config.build(CFG)
    app["groups"][1]["name"] = app["groups"][0]["name"]
    assert app_config.check(app) == ["duplicate group name"]


def _with_prefix(p):
    c = copy.deepcopy(CFG)
    c["cards"].setdefault("night", {})["publish_prefix"] = p
    return c


@pytest.mark.parametrize("cfg, dry, expected", [
    (_with_prefix("review/"), False, "review/app-config.json"),   # until #38 ships (#81's switch)
    (_with_prefix(""), False, "app-config.json"),                 # #38 in the gate
    (_with_prefix("review/"), True, "app-config.json"),           # dry runs publish at the top
], ids=["review", "live", "dry-run"])
def test_written_next_to_the_bundle(cfg, dry, expected):
    s = MemoryStorage()
    pre = app_config.prefix(cfg, {"night": "2026-12-07", "dry_run": dry})
    assert app_config.publish(s, app_config.checked(cfg), pre) == expected
    got, _ = s.get_json("cards", expected)
    assert got == app_config.build(cfg)


def test_real_night_without_the_prefix_key_raises():
    """No silent fallback to the top level, where the phone reads: real cards stay in review/ (#81)."""
    c = copy.deepcopy(CFG)
    (c["cards"].get("night") or {}).pop("publish_prefix", None)
    with pytest.raises(KeyError):
        app_config.prefix(c, {"dry_run": False})
    assert app_config.prefix(c, {"dry_run": True}) == ""


def test_invalid_config_fails_before_the_bundle_is_written():
    s = MemoryStorage()
    night = {"night": "2026-12-07", "dry_run": True}
    publish = job.Publish(s, _cfg("retention", seen_until="session"))
    with pytest.raises(RuntimeError, match="app config failed check"):
        publish.start(night, {}, datetime(2026, 12, 8, tzinfo=timezone.utc))
    assert s.list("cards") == [] and "published" not in night


def test_dry_night_publishes_the_app_config():
    s = MemoryStorage()
    js = jobstate.JobState(s)
    t0 = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)
    job.submit(js, CFG, t0, "2026-12-07", dry_run=True)
    job.collect(js, CFG, t0 + timedelta(minutes=21))
    job.collect(js, CFG, t0 + timedelta(minutes=45))
    n, _ = js.load_night("2026-12-07")
    assert n["closed"] and n["published"]
    got, _ = s.get_json("cards", "app-config.json")
    assert got == app_config.build(CFG)
