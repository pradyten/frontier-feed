#!/usr/bin/env python3
"""Make the phone's set-up QR code from two R2 tokens (#58). Runs on the owner's computer only.

The QR carries the R2 account ID, a read-only token for the cards bucket, a read-write token for
the sync bucket and a renewal date (format: android/core/model/.../SetupPayload.kt). Before it
shows anything, the script runs the same four checks as the phone, against R2:

  1. the cards token can read the cards bucket;
  2. the sync token can write, read back and delete a probe in the sync bucket;
  3. the cards token can NOT write (a write must be refused);
  4. neither token can read the other bucket.

Any failure stops the script with a plain message, and no QR is made.

Secrets: every value is typed (or pasted) into hidden prompts, never passed as arguments, so they
stay out of shell history. Nothing is written to disk except the QR image, which goes to the OS
temp folder (never inside this repo) and is deleted when you press Enter. Nothing secret is
printed; key IDs show only their first 4 characters.

    pip install boto3 segno          # boto3: Apache-2.0; segno 1.6.6: BSD-3-Clause (LICENSE read)
    python scripts/make_setup_qr.py --dev        # the dev buckets: ff-cards-dev, ff-sync-dev
    python scripts/make_setup_qr.py              # the real buckets: ff-cards, ff-sync
    python scripts/make_setup_qr.py --terminal   # print the QR in the terminal instead

Owner steps (Cloudflare dashboard; R2 API tokens docs):
  1. R2 object storage > Overview > Account Details > API Tokens: Manage.
  2. Create Account API token "ff-phone-cards": Object Read only, specific bucket: the cards
     bucket. If the form offers an expiry, set 1 year and use the same date for --expires.
  3. Create "ff-phone-sync": Object Read & Write, specific bucket: the sync bucket, same expiry.
  4. Run this script and paste the account ID and the two key pairs when asked.
  5. On the phone: Scan set-up code. All four checks should pass. Then press Enter here.
  6. Renewal: new tokens, run this again, re-scan, then revoke the old tokens.
     Lost phone: revoke both tokens on the same page.

If the R2 token form has no hard expiry, --expires is a rotation reminder, not a cut-off.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parent.parent
VERSION = 1
MAX_LENGTH = 1024  # characters; the phone refuses longer codes
BUCKETS = {"prod": ("ff-cards", "ff-sync"), "dev": ("ff-cards-dev", "ff-sync-dev")}
INDEX_KEY = "index.json"
PROBE_PREFIX = "setup-probe/"

# The same shapes the phone accepts (SetupPayload.kt).
ACCOUNT_ID = re.compile(r"^[0-9a-f]{32}$")
BUCKET = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
KEY_ID = re.compile(r"^[A-Za-z0-9]{16,128}$")
SECRET = re.compile(r"^[A-Za-z0-9/+=]{32,128}$")


class InputError(ValueError):
    """A typed value has the wrong shape. The message never contains the value."""


@dataclass(frozen=True)
class Token:
    bucket: str
    key_id: str
    secret: str

    def __repr__(self) -> str:  # never shows the secret, e.g. in a traceback
        return f"Token(bucket={self.bucket!r}, key_id={mask(self.key_id)!r}, secret=<hidden>)"


def mask(value: str) -> str:
    return f"{value[:4]}… ({len(value)} characters)"


def endpoint(account: str) -> str:
    return f"https://{account}.r2.cloudflarestorage.com"


def validate(account: str, cards: Token, sync: Token, expires: date, today: date) -> None:
    if not ACCOUNT_ID.match(account):
        raise InputError("the account ID should be 32 characters of 0-9 and a-f")
    for name, t in (("cards", cards), ("sync", sync)):
        if not BUCKET.match(t.bucket):
            raise InputError(f"the {name} bucket name isn't a valid bucket name")
        if not KEY_ID.match(t.key_id):
            raise InputError(f"the {name} Access Key ID doesn't look right (letters and digits, usually 32)")
        if not SECRET.match(t.secret):
            raise InputError(f"the {name} Secret Access Key doesn't look right (usually 64 characters)")
    if cards.bucket == sync.bucket:
        raise InputError("the cards and sync tokens need different buckets")
    if expires <= today:
        raise InputError("the renewal date must be after today")


def build_code(account: str, cards: Token, sync: Token, expires: date) -> str:
    """The set-up code: compact JSON in the field order the phone writes it."""
    code = json.dumps({
        "ff": VERSION, "a": account,
        "c": [cards.bucket, cards.key_id, cards.secret],
        "s": [sync.bucket, sync.key_id, sync.secret],
        "x": expires.isoformat(),
    }, separators=(",", ":"))
    if len(code) > MAX_LENGTH:
        raise InputError("the code is too long for the phone; check the pasted values")
    return code


# ---- checks against R2 ----------------------------------------------------------------------
@dataclass
class Check:
    name: str
    status: str            # "passed", "failed", "skipped"
    detail: str = ""


CHECK_NAMES = [
    "cards token can read the cards bucket",
    "sync token can write and read the sync bucket",
    "cards token can't write",
    "each token reaches only its own bucket",
]


class Unreachable(Exception):
    pass


def _status(e) -> int:
    return int(getattr(e, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode", 0) or 0)


def _code(e) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))


def _is_auth(e) -> bool:
    return _status(e) in (401, 403) or _code(e) in ("AccessDenied", "Unauthorized", "InvalidAccessKeyId",
                                                    "SignatureDoesNotMatch")


def make_boto_client(endpoint_url: str, key_id: str, secret: str):
    """A boto3 S3 client for R2, set up like the nightly job's (backend/frontier_feed/storage.py)."""
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=endpoint_url, aws_access_key_id=key_id,
                        aws_secret_access_key=secret, region_name="auto",
                        config=Config(retries={"max_attempts": 2, "mode": "standard"},
                                      connect_timeout=10, read_timeout=20))


def run_checks(account: str, cards: Token, sync: Token,
               make_client: Callable = make_boto_client, probe_id: str | None = None) -> list[Check]:
    """The phone's four set-up checks (SetupVerifier.kt), with boto3. Never raises for R2 errors."""
    from botocore.exceptions import BotoCoreError, ClientError

    url = endpoint(account)
    c = make_client(url, cards.key_id, cards.secret)
    s = make_client(url, sync.key_id, sync.secret)
    probe = f"{PROBE_PREFIX}owner-script-{probe_id or secrets.token_hex(8)}.json"

    def guarded(fn):
        try:
            return fn()
        except ClientError as e:
            if _is_auth(e):
                return "failed", "R2 refused this token: it may be mistyped, revoked or missing a permission"
            if _code(e) == "NoSuchBucket":
                return "failed", "the bucket doesn't exist; check its name"
            return "failed", f"R2 answered with an error ({_code(e) or _status(e)})"
        except BotoCoreError:
            raise Unreachable() from None

    def cards_read():
        try:
            c.get_object(Bucket=cards.bucket, Key=INDEX_KEY)["Body"].read()
        except ClientError as e:
            if _code(e) != "NoSuchKey":
                raise
        return "passed", ""

    def sync_read_write():
        body = b'{"probe":true}'
        s.put_object(Bucket=sync.bucket, Key=probe, Body=body, ContentType="application/json")
        try:
            back = s.get_object(Bucket=sync.bucket, Key=probe)["Body"].read()
        finally:
            s.delete_object(Bucket=sync.bucket, Key=probe)
        return ("passed", "") if back == body else ("failed", "R2 returned something different from what was written")

    def cards_read_only():
        try:
            c.put_object(Bucket=cards.bucket, Key=probe, Body=b'{"probe":true}', ContentType="application/json")
        except ClientError as e:
            if _is_auth(e):
                return "passed", ""
            raise
        try:
            c.delete_object(Bucket=cards.bucket, Key=probe)
        except (ClientError, BotoCoreError):
            pass
        return "failed", "the cards token can write: recreate it as Object Read only"

    def buckets_separate():
        for client, other in ((c, sync.bucket), (s, cards.bucket)):
            try:
                client.get_object(Bucket=other, Key=INDEX_KEY)["Body"].read()
            except ClientError as e:
                if _is_auth(e):
                    continue
                if _code(e) not in ("NoSuchKey",):
                    raise
            return "failed", "a token can reach the other bucket: limit each token to its one bucket"
        return "passed", ""

    results: list[Check] = []
    reachable = True
    for name, fn in zip(CHECK_NAMES, (cards_read, sync_read_write, cards_read_only, buckets_separate)):
        if not reachable:
            results.append(Check(name, "skipped"))
            continue
        try:
            status, detail = guarded(fn)
        except Unreachable:
            reachable = False
            status, detail = "failed", "couldn't reach R2: check the connection and the account ID"
        results.append(Check(name, status, detail))
    return results


# ---- showing the QR ---------------------------------------------------------------------------
def _open_image(path: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    elif os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606 - the owner's own viewer
    else:
        subprocess.run(["xdg-open", path], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO)
        return True
    except ValueError:
        return False


def show_qr(code: str, terminal: bool, *, make_qr=None, opener: Callable[[str], None] = _open_image,
            wait: Callable[[str], str] = input, out=sys.stdout) -> None:
    """Shows the QR until Enter is pressed. The PNG lives in the OS temp folder and is deleted
    afterwards, also on Ctrl-C."""
    if make_qr is None:
        import segno
        make_qr = lambda text: segno.make(text, error="m", micro=False)  # noqa: E731
    qr = make_qr(code)
    prompt = "Scan it with the app (Scan set-up code). Press Enter when the phone shows all four checks passed… "
    if terminal:
        qr.terminal(out=out, compact=True)
        wait(prompt)
        print("\033[2J\033[H", end="", file=out)  # clear the screen so the QR doesn't stay visible
        return
    fd, path = tempfile.mkstemp(prefix="ff-setup-", suffix=".png")
    os.close(fd)
    try:
        if _inside_repo(Path(path)):
            raise RuntimeError("the temp folder is inside the repo; refusing to write the QR there")
        qr.save(path, scale=8, border=4)
        opener(path)
        wait(prompt)
    finally:
        try:
            size = os.path.getsize(path)
            with open(path, "r+b") as f:   # overwrite, then delete
                f.write(b"\0" * size)
        except OSError:
            pass
        try:
            os.remove(path)
        except OSError:
            pass
    print("The QR image was deleted. Close the image viewer if it's still open.", file=out)


# ---- main -------------------------------------------------------------------------------------
def read_inputs(ask: Callable[[str], str]) -> tuple[str, str, str, str, str]:
    """Account ID and the two key pairs, from hidden prompts."""
    account = ask("R2 account ID (hidden): ").strip()
    c_id = ask("Cards token Access Key ID (hidden): ").strip()
    c_secret = ask("Cards token Secret Access Key (hidden): ").strip()
    s_id = ask("Sync token Access Key ID (hidden): ").strip()
    s_secret = ask("Sync token Secret Access Key (hidden): ").strip()
    return account, c_id, c_secret, s_id, s_secret


def main(argv: list[str] | None = None, *, ask: Callable[[str], str] = getpass.getpass,
         make_client: Callable = make_boto_client, show: Callable = show_qr,
         today: date | None = None, out=sys.stdout) -> int:
    today = today or date.today()
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--dev", action="store_true", help="use the dev buckets (ff-cards-dev, ff-sync-dev)")
    p.add_argument("--cards-bucket", help="override the cards bucket name")
    p.add_argument("--sync-bucket", help="override the sync bucket name")
    p.add_argument("--expires", type=date.fromisoformat, default=today + timedelta(days=365),
                   help="renewal date, YYYY-MM-DD (default: a year from today)")
    p.add_argument("--terminal", action="store_true", help="print the QR in the terminal instead of an image")
    args = p.parse_args(argv)

    cards_bucket, sync_bucket = BUCKETS["dev" if args.dev else "prod"]
    cards_bucket = args.cards_bucket or cards_bucket
    sync_bucket = args.sync_bucket or sync_bucket

    account, c_id, c_secret, s_id, s_secret = read_inputs(ask)
    cards, sync = Token(cards_bucket, c_id, c_secret), Token(sync_bucket, s_id, s_secret)
    try:
        validate(account, cards, sync, args.expires, today)
        code = build_code(account, cards, sync, args.expires)
    except InputError as e:
        print(f"Stopped: {e}.", file=out)
        return 2
    print(f"Account {mask(account)}; cards {cards.bucket} with key {mask(cards.key_id)}; "
          f"sync {sync.bucket} with key {mask(sync.key_id)}; renew by {args.expires}.", file=out)

    print("Checking both tokens with R2…", file=out)
    results = run_checks(account, cards, sync, make_client)
    for r in results:
        line = f"  {r.status.upper():8} {r.name}"
        print(line + (f": {r.detail}" if r.detail else ""), file=out)
    if any(r.status != "passed" for r in results):
        print("Stopped: no QR code was made. Fix the token(s) above and run this again.", file=out)
        return 1

    show(code, args.terminal)
    print(f"Done. Set a reminder to renew the tokens before {args.expires}. "
          "If this replaced older tokens, revoke those now.", file=out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(130)
