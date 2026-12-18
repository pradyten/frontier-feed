"""cards/app-config.json: the phone's settings, written by the nightly job at publish (#59).

Every value comes from config/pipeline.yaml: group names, shares and colours from
`fields.active`, the rest from `app`. The file follows `schemas/app-config.schema.json`; `check`
also checks what JSON Schema can't (shares sum to about 1, unique keys and names).

It goes next to the night's bundle: under `cards.night.publish_prefix` ("review/" until #38
ships) for real nights and at the top level for dry runs. `job.Publish` uses `prefix` for the
bundle, the index and this file, so they can't drift. The file holds no personal data.
"""

from __future__ import annotations

import json
from functools import lru_cache

from jsonschema import Draft202012Validator

from .config import ROOT

SCHEMA_VERSION = "1"
SCHEMA_FILE = ROOT / "schemas" / "app-config.schema.json"
EXAMPLE_FILE = ROOT / "schemas" / "examples" / "app-config.example.json"
KEY = "app-config.json"
# The `app` keys the phone reads, by section (implementation plan section 6). A new key is added
# here and to the schema together; M2 adds app.concepts and app.ranking.
SECTIONS = {"gestures": ("quick_swipe_s",), "retention": ("unseen_days", "seen_until"),
            "figures": ("max_bytes",)}
SHARE_TOLERANCE = 0.01      # shares are rounded in the config (3 x 0.283 + 2 x 0.075 = 0.999)


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def build(cfg: dict) -> dict:
    """The app config from the pipeline config. Raises KeyError if a needed value is missing."""
    groups = [{"key": key, "name": g["name"], "share": g["share"],
               "color": g["color"], "text_color": g["text_color"]}
              for key, g in cfg["fields"]["active"].items()]
    a = cfg["app"]
    return {"schema_version": SCHEMA_VERSION, "groups": groups,
            **{section: {k: a[section][k] for k in keys} for section, keys in SECTIONS.items()}}


def check(app: dict) -> list[str]:
    """Problems with an app config: schema errors (paths only), then the cross-field checks."""
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.validator}"
              for e in _validator().iter_errors(app)]
    if errors:
        return errors
    total = sum(g["share"] for g in app["groups"])
    if abs(total - 1) > SHARE_TOLERANCE:
        errors.append(f"group shares sum to {total:.3f}, not 1")
    for field in ("key", "name"):
        values = [g[field] for g in app["groups"]]
        if len(values) != len(set(values)):
            errors.append(f"duplicate group {field}")
    return errors


def prefix(cfg: dict, night: dict) -> str:
    """Where tonight's files go in the cards bucket: the bundle, the index and app-config.json all
    use this one value. Dry runs write at the top level. A real night needs
    `cards.night.publish_prefix` and raises KeyError without it, so a missing key can't put
    unchecked cards where the phone reads them (#81)."""
    if night.get("dry_run"):
        return ""
    return cfg["cards"]["night"]["publish_prefix"]


def checked(cfg: dict) -> dict:
    """Builds and checks the app config. Raises if it is invalid, so the publish stage fails (and
    alerts) before the bundle is written rather than send the phone a broken file."""
    app = build(cfg)
    problems = check(app)
    if problems:
        raise RuntimeError(f"app config failed check: {'; '.join(problems)}")
    return app


def publish(storage, app: dict, prefix: str) -> str:
    """Writes a checked app config (from `checked`) under `prefix`; returns its key."""
    key = prefix + KEY
    storage.put_json("cards", key, app)
    return key


def render(cfg: dict) -> str:
    """The committed example's text (schemas/examples/app-config.example.json)."""
    return json.dumps(build(cfg), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":       # python -m frontier_feed.app_config  (regenerates the example)
    from . import config
    EXAMPLE_FILE.write_text(render(config.load()), encoding="utf-8", newline="\n")
    print(f"wrote {EXAMPLE_FILE.relative_to(ROOT)}")
