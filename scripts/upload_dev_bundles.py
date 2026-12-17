#!/usr/bin/env python3
"""Upload synthetic test bundles to the DEV cards bucket (#58), for phone checks against R2.

Bundles are made from schemas/examples/bundle.example.json (invented text only, no paper text and
no generated card): one bundle per night, dates shifted, card ids re-hashed so each is unique.
They are added to the bucket's index.json the way the nightly job adds a night (same entry
format, sorted by date), so the phone syncs them like real nights.

It only ever writes to a bucket whose name ends in "-dev" (default ff-cards-dev). It needs a
token with Object Read & Write on that bucket alone (not the phone's read-only cards token).
The account ID and the key pair are read from hidden prompts; nothing is written to disk.

    pip install boto3
    python scripts/upload_dev_bundles.py --dry-run             # show what would be uploaded
    python scripts/upload_dev_bundles.py                       # 7 nights ending today
    python scripts/upload_dev_bundles.py --nights 1            # just today's (e.g. a daily test)
    python scripts/upload_dev_bundles.py --bad 2               # 2 broken cards in the middle night
"""
from __future__ import annotations

import argparse
import copy
import getpass
import hashlib
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "schemas" / "examples" / "bundle.example.json"
INDEX_KEY = "index.json"
ACCOUNT_ID = re.compile(r"^[0-9a-f]{32}$")


def card_id(night: str, i: int) -> str:
    return "c1-" + hashlib.sha256(f"{night}/{i}".encode()).hexdigest()[:16]


def make_bundle(example: dict, night: date, good: int, bad: int = 0) -> dict:
    """[good] valid cards and [bad] cards with a malformed id (the phone must skip those)."""
    template = example["cards"][0]
    cards = []
    for i in range(good + bad):
        c = copy.deepcopy(template)
        c["id"] = card_id(night.isoformat(), i) if i < good else f"not-an-id-{i}"
        c["created"] = night.isoformat()
        c["expires"] = (night + timedelta(days=90)).isoformat()
        cards.append(c)
    b = copy.deepcopy(example)
    b["run_date"] = night.isoformat()
    b["cards"] = cards
    return b


def plan(example: dict, last: date, nights: int, per_night: int, bad: int) -> list[tuple[str, dict, int]]:
    """(key, bundle, valid card count) per night, oldest first. Broken cards go in the middle night."""
    out = []
    dates = [last - timedelta(days=n) for n in range(nights - 1, -1, -1)]
    for i, d in enumerate(dates):
        b = make_bundle(example, d, per_night, bad if i == len(dates) // 2 else 0)
        out.append((f"bundles/{d.isoformat()}.json", b, per_night))
    return out


def merge_index(index: dict | None, entries: list[tuple[str, int]]) -> dict:
    """Adds or replaces each night's entry, like the job's Publish stage."""
    index = copy.deepcopy(index) if index else {"bundles": []}
    for key, count in entries:
        night = key.removeprefix("bundles/").removesuffix(".json")
        index["bundles"] = [x for x in index["bundles"] if x["date"] != night]
        index["bundles"].append({"date": night, "key": key, "cards": count})
    index["bundles"].sort(key=lambda x: x["date"])
    return index


def make_boto_client(endpoint_url: str, key_id: str, secret: str):
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=endpoint_url, aws_access_key_id=key_id,
                        aws_secret_access_key=secret, region_name="auto",
                        config=Config(retries={"max_attempts": 3, "mode": "standard"}))


def main(argv: list[str] | None = None, *, ask: Callable[[str], str] = getpass.getpass,
         make_client: Callable = make_boto_client, today: date | None = None, out=sys.stdout) -> int:
    today = today or date.today()
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--bucket", default="ff-cards-dev", help="dev cards bucket (must end in -dev)")
    p.add_argument("--nights", type=int, default=7, help="how many nights, ending with --last (default 7)")
    p.add_argument("--last", type=date.fromisoformat, default=today, help="the newest night (default today)")
    p.add_argument("--cards", type=int, default=3, help="valid cards per night (default 3)")
    p.add_argument("--bad", type=int, default=0, help="broken cards in the middle night (default 0)")
    p.add_argument("--dry-run", action="store_true", help="print the plan; no prompts, no uploads")
    args = p.parse_args(argv)

    if not args.bucket.endswith("-dev"):
        print("Stopped: this script only writes to dev buckets (names ending in -dev).", file=out)
        return 2
    if not 1 <= args.nights <= 90 or not 0 <= args.cards <= 50 or not 0 <= args.bad <= 10:
        print("Stopped: --nights 1-90, --cards 0-50, --bad 0-10.", file=out)
        return 2

    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    bundles = plan(example, args.last, args.nights, args.cards, args.bad)
    for key, b, n in bundles:
        print(f"  {args.bucket}/{key}: {n} valid, {len(b['cards']) - n} broken", file=out)
    if args.dry_run:
        print("Dry run: nothing uploaded.", file=out)
        return 0

    account = ask("R2 account ID (hidden): ").strip()
    key_id = ask(f"Access Key ID of a read-write token on {args.bucket} (hidden): ").strip()
    secret = ask("Secret Access Key (hidden): ").strip()
    if not ACCOUNT_ID.match(account):
        print("Stopped: the account ID should be 32 characters of 0-9 and a-f.", file=out)
        return 2
    from botocore.exceptions import BotoCoreError, ClientError
    s3 = make_client(f"https://{account}.r2.cloudflarestorage.com", key_id, secret)
    try:
        for key, b, _ in bundles:
            s3.put_object(Bucket=args.bucket, Key=key, Body=json.dumps(b).encode(), ContentType="application/json")
        try:
            index = json.loads(s3.get_object(Bucket=args.bucket, Key=INDEX_KEY)["Body"].read())
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NoSuchKey":
                raise
            index = None
        index = merge_index(index, [(k, n) for k, _, n in bundles])
        s3.put_object(Bucket=args.bucket, Key=INDEX_KEY, Body=json.dumps(index).encode(), ContentType="application/json")
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        print(f"Stopped: R2 refused the upload ({code}). Is the token read-write on {args.bucket}?", file=out)
        return 1
    except BotoCoreError:
        print("Stopped: couldn't reach R2. Check the connection and the account ID.", file=out)
        return 1
    print(f"Uploaded {len(bundles)} bundles; the index now lists {len(index['bundles'])} nights.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
