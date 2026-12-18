#!/usr/bin/env python3
"""Make the SigV4 test vectors the Android R2 client is checked against (#58).

The phone signs its R2 requests with a small hand-written AWS Signature Version 4 signer
(android/core/r2, `SigV4Signer`). This script signs the same requests with botocore, the library
the nightly job already uses against R2, and writes what botocore produced: the canonical request,
the string to sign, the signature and the Authorization header. The Kotlin tests must match every
field exactly.

Everything here is fake: a made-up account id, key id and secret, and a fixed clock. Nothing is
sent anywhere.

    pip install botocore
    python scripts/sigv4_vectors.py            # rewrites the vectors file
    python scripts/sigv4_vectors.py --check    # fails if the file is out of date

Signing follows botocore's S3 rules (`S3SigV4Auth`): the object key is percent-encoded once
(everything except A-Z a-z 0-9 - _ . ~ and /), the path is not normalised, query keys and values
are encoded with only - _ . ~ left as they are, and the body's SHA-256 is sent in
x-amz-content-sha256 and signed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import botocore
import botocore.auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

OUT = Path(__file__).resolve().parent.parent / "android/core/r2/src/test/resources/sigv4_vectors.json"

# Fake values with the real shapes: R2 account ids and key ids are 32 hex characters, secrets 64.
ACCOUNT = "0123456789abcdef0123456789abcdef"
KEY_ID = "00000000000000000000000000000fff"
SECRET = "f" * 8 + "0" * 48 + "e" * 8
HOST = f"{ACCOUNT}.r2.cloudflarestorage.com"
REGION, SERVICE = "auto", "s3"

CASES = [
    # name, time, method, bucket, key, query params, extra headers, body
    ("get_index", "2026-12-17T08:30:00", "GET", "ff-cards", "index.json", [], {}, ""),
    ("get_index_if_none_match", "2026-12-17T08:30:00", "GET", "ff-cards", "index.json", [],
     {"If-None-Match": '"0123456789abcdef0123456789abcdef"'}, ""),
    ("get_bundle", "2026-12-17T08:30:05", "GET", "ff-cards", "bundles/2026-12-07.json", [], {}, ""),
    ("put_probe", "2026-12-17T08:31:00", "PUT", "ff-sync",
     "setup-probe/6f1c2a3b-0000-4000-8000-000000000001.json", [],
     {"Content-Type": "application/json"}, '{"probe":true,"at":"2026-12-17T08:31:00Z"}'),
    ("delete_probe", "2026-12-17T08:31:01", "DELETE", "ff-sync",
     "setup-probe/6f1c2a3b-0000-4000-8000-000000000001.json", [], {}, ""),
    ("put_empty_body", "2026-12-31T23:59:59", "PUT", "ff-sync-dev", "empty.txt", [],
     {"Content-Type": "text/plain"}, ""),
    ("list_v2", "2027-01-01T00:00:00", "GET", "ff-sync", "",
     [("list-type", "2"), ("prefix", "state/dev-1/")], {}, ""),
    ("list_v2_continuation", "2027-01-01T00:00:01", "GET", "ff-sync", "",
     [("prefix", "state/dev 1/~x"), ("list-type", "2"), ("continuation-token", "1a+b/c=="),
      ("max-keys", "1000")], {}, ""),
    ("key_space_unicode_tilde", "2026-12-17T12:00:00", "GET", "ff-cards-dev",
     "gestures/dev 1/naïve~file(1).jsonl", [], {}, ""),
    ("key_reserved_chars", "2026-12-17T12:00:00", "PUT", "ff-sync", "a+b=c&d;e,f!g'h*.json", [],
     {"Content-Type": "application/json"}, '{"\u00e9":"caf\u00e9 \u2615"}'),
    ("header_whitespace", "2026-12-17T12:00:00", "GET", "ff-cards", "index.json", [],
     {"If-None-Match": '  "a   b"  '}, ""),
]


def sign_case(case) -> dict:
    name, when, method, bucket, key, params, headers, body = case
    path = f"/{bucket}/{quote(key, safe='/~')}" if key else f"/{bucket}"
    req = AWSRequest(method=method, url=f"https://{HOST}{path}", params=params or None,
                     headers=dict(headers), data=body.encode("utf-8"))
    auth = botocore.auth.S3SigV4Auth(Credentials(KEY_ID, SECRET), SERVICE, REGION)
    now = dt.datetime.fromisoformat(when)
    with mock.patch.object(botocore.auth, "get_current_datetime", return_value=now):
        auth.add_auth(req)
    authorization = req.headers["Authorization"]
    del req.headers["Authorization"]            # recompute what add_auth signed, without its output
    canonical = auth.canonical_request(req)
    sts = auth.string_to_sign(req, canonical)
    signature = auth.signature(sts, req)
    assert authorization.endswith("Signature=" + signature), name
    return {
        "name": name,
        "input": {"time": when + "Z", "method": method, "bucket": bucket, "key": key,
                  "query": [list(p) for p in params], "headers": headers, "body": body},
        "expected": {
            "canonical_uri": path,
            "canonical_query": auth.canonical_query_string(req),
            "canonical_request": canonical,
            "string_to_sign": sts,
            "signature": signature,
            "authorization": authorization,
            "x_amz_date": req.headers["X-Amz-Date"],
            "x_amz_content_sha256": req.headers["X-Amz-Content-SHA256"],
        },
    }


def build() -> str:
    doc = {
        "about": "SigV4 vectors from botocore for the Android R2 signer (#58). Fake credentials; "
                 "regenerate with scripts/sigv4_vectors.py.",
        "botocore": botocore.__version__,
        "account_id": ACCOUNT, "host": HOST, "region": REGION, "service": SERVICE,
        "access_key_id": KEY_ID, "secret_access_key": SECRET,
        "cases": [sign_case(c) for c in CASES],
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail if the vectors file is out of date")
    args = ap.parse_args()
    text = build()
    if args.check:
        old = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        # the botocore version line may differ; compare everything else
        strip = lambda s: "\n".join(l for l in s.splitlines() if '"botocore"' not in l)
        if strip(old) != strip(text):
            print(f"{OUT} is out of date: run python scripts/sigv4_vectors.py", file=sys.stderr)
            return 1
        print("sigv4 vectors up to date")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {len(CASES)} cases to {OUT.relative_to(Path.cwd()) if OUT.is_relative_to(Path.cwd()) else OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
