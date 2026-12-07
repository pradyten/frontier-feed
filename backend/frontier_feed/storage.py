"""Private object storage: three buckets by role (implementation plan section 4, DECISIONS #48).

- `cards`: the job writes, the phone reads (bundles, status).
- `sync`:  the phone writes, the job reads (gestures, state snapshots).
- `job`:   job state, ledger, run logs, backups. The phone has no access.

One small interface with three implementations: `R2Storage` (Cloudflare R2 over the S3 API),
`LocalStorage` (a folder, for runs on the engineer's machine) and `MemoryStorage` (tests).

Every call is metered in R2's terms (pricing page, checked 2026-12-07): Class A = PutObject,
ListObjects(V2), CopyObject; Class B = GetObject, HeadObject; DeleteObject is free. The job adds the
meter to the monthly ledger and alerts well before the free tier's limits (`jobstate`).

`put` takes `if_match` (an etag) or `if_none_match=True`; R2 evaluates both atomically, so two runs
can never overwrite each other's job state (`PreconditionFailed`).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROLES = ("cards", "sync", "job")
DEFAULT_BUCKETS = {"cards": "ff-cards", "sync": "ff-sync", "job": "ff-job"}
# R2 free tier per month (pricing page, checked 2026-12-07).
FREE_TIER = {"class_a": 1_000_000, "class_b": 10_000_000, "storage_gb_month": 10.0}


class PreconditionFailed(Exception):
    """A conditional put lost: someone else wrote the object since it was read."""


@dataclass
class Obj:
    data: bytes
    etag: str

    def json(self):
        return json.loads(self.data.decode("utf-8"))


class Meter:
    """Operations by R2 class, and bytes written, for one run."""

    def __init__(self):
        self.ops = Counter()

    def a(self, n: int = 1):
        self.ops["class_a"] += n

    def b(self, n: int = 1):
        self.ops["class_b"] += n

    def as_dict(self) -> dict:
        return {"class_a": self.ops["class_a"], "class_b": self.ops["class_b"],
                "bytes_written": self.ops["bytes_written"]}


def _etag(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()  # noqa: S324 - an etag, not security


class Storage:
    """get / put / list / delete by bucket role. Subclasses implement the _raw methods."""

    def __init__(self):
        self.meter = Meter()

    def get(self, role: str, key: str) -> Obj | None:
        self._role(role)
        self.meter.b()
        return self._get(role, key)

    def put(self, role: str, key: str, data: bytes, *, if_match: str | None = None,
            if_none_match: bool = False, content_type: str = "application/json") -> str:
        self._role(role)
        if if_match and if_none_match:
            raise ValueError("if_match and if_none_match together")
        self.meter.a()
        self.meter.ops["bytes_written"] += len(data)
        return self._put(role, key, data, if_match, if_none_match, content_type)

    def list(self, role: str, prefix: str = "") -> list[tuple[str, int]]:
        """[(key, size)] under prefix. Each page of up to 1,000 keys is one Class A operation."""
        self._role(role)
        return self._list(role, prefix)

    def delete(self, role: str, key: str) -> None:
        self._role(role)
        self._delete(role, key)

    # JSON helpers ---------------------------------------------------------------------------
    def get_json(self, role: str, key: str):
        o = self.get(role, key)
        return (o.json(), o.etag) if o else (None, None)

    def put_json(self, role: str, key: str, obj, **kw) -> str:
        data = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
        return self.put(role, key, data, **kw)

    def stored_bytes(self) -> int:
        return sum(size for role in ROLES for _, size in self.list(role))

    @staticmethod
    def _role(role: str):
        if role not in ROLES:
            raise ValueError(f"unknown bucket role {role!r}")


class MemoryStorage(Storage):
    def __init__(self):
        super().__init__()
        self.objects: dict[tuple[str, str], bytes] = {}

    def _check(self, role, key, if_match, if_none_match):
        cur = self.objects.get((role, key))
        if if_none_match and cur is not None:
            raise PreconditionFailed(f"{role}/{key} exists")
        if if_match is not None and (cur is None or _etag(cur) != if_match):
            raise PreconditionFailed(f"{role}/{key} changed")

    def _get(self, role, key):
        data = self.objects.get((role, key))
        return Obj(data, _etag(data)) if data is not None else None

    def _put(self, role, key, data, if_match, if_none_match, content_type):
        self._check(role, key, if_match, if_none_match)
        self.objects[(role, key)] = data
        return _etag(data)

    def _list(self, role, prefix):
        keys = sorted((k, len(v)) for (r, k), v in self.objects.items() if r == role and k.startswith(prefix))
        self.meter.a(max(1, -(-len(keys) // 1000)))
        return keys

    def _delete(self, role, key):
        self.objects.pop((role, key), None)


class LocalStorage(MemoryStorage):
    """A folder per role under root. Conditional puts are checked but not atomic (one user)."""

    def __init__(self, root: Path):
        Storage.__init__(self)
        self.root = Path(root)

    def _path(self, role, key) -> Path:
        p = (self.root / role / key).resolve()
        if not p.is_relative_to((self.root / role).resolve()):
            raise ValueError(f"key escapes its bucket: {key!r}")
        return p

    def _get(self, role, key):
        p = self._path(role, key)
        if not p.exists():
            return None
        data = p.read_bytes()
        return Obj(data, _etag(data))

    def _put(self, role, key, data, if_match, if_none_match, content_type):
        cur = self._get(role, key)
        if if_none_match and cur is not None:
            raise PreconditionFailed(f"{role}/{key} exists")
        if if_match is not None and (cur is None or cur.etag != if_match):
            raise PreconditionFailed(f"{role}/{key} changed")
        p = self._path(role, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
        return _etag(data)

    def _list(self, role, prefix):
        base = self.root / role
        keys = sorted((f.relative_to(base).as_posix(), f.stat().st_size) for f in base.rglob("*")
                      if f.is_file() and not f.name.endswith(".tmp")) if base.exists() else []
        keys = [k for k in keys if k[0].startswith(prefix)]
        self.meter.a(max(1, -(-len(keys) // 1000)))
        return keys

    def _delete(self, role, key):
        p = self._path(role, key)
        if p.exists():
            p.unlink()


class R2Storage(Storage):
    """Cloudflare R2 through its S3-compatible API (boto3, region "auto", R2 docs 2026-12-07)."""

    def __init__(self, endpoint: str, key_id: str, secret: str, buckets: dict[str, str] | None = None,
                 checksums: str = "when_supported"):
        super().__init__()
        import boto3
        from botocore.config import Config
        self.buckets = buckets or dict(DEFAULT_BUCKETS)
        # checksums: botocore's default ("when_supported") sends CRC checksums on every put;
        # "when_required" is the fallback if R2 rejects them (#53: tested in the dry run).
        self.s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key_id,
                               aws_secret_access_key=secret, region_name="auto",
                               config=Config(request_checksum_calculation=checksums,
                                             response_checksum_validation=checksums,
                                             retries={"max_attempts": 5, "mode": "standard"}))

    @classmethod
    def from_env(cls) -> R2Storage:
        """Secrets come from the run's environment (GitHub Secrets), never from files."""
        missing = [k for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY") if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        buckets = {r: os.environ.get(f"R2_BUCKET_{r.upper()}", b) for r, b in DEFAULT_BUCKETS.items()}
        return cls(os.environ["R2_ENDPOINT"], os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"],
                   buckets, os.environ.get("R2_CHECKSUMS") or "when_supported")

    @staticmethod
    def _code(e) -> str:
        return str(e.response.get("Error", {}).get("Code", "")) if hasattr(e, "response") else ""

    def _get(self, role, key):
        from botocore.exceptions import ClientError
        try:
            r = self.s3.get_object(Bucket=self.buckets[role], Key=key)
        except ClientError as e:
            if self._code(e) in ("NoSuchKey", "404"):
                return None
            raise
        return Obj(r["Body"].read(), r["ETag"].strip('"'))

    def _put(self, role, key, data, if_match, if_none_match, content_type):
        from botocore.exceptions import ClientError
        kw = {"Bucket": self.buckets[role], "Key": key, "Body": data, "ContentType": content_type}
        if if_match:
            kw["IfMatch"] = f'"{if_match}"'
        if if_none_match:
            kw["IfNoneMatch"] = "*"
        try:
            r = self.s3.put_object(**kw)
        except ClientError as e:
            # 412: the condition failed; 409: a concurrent conditional write won the race
            if self._code(e) in ("PreconditionFailed", "412", "ConditionalRequestConflict", "409"):
                raise PreconditionFailed(f"{role}/{key}") from None
            raise
        return r["ETag"].strip('"')

    def _list(self, role, prefix):
        out, token = [], None
        while True:
            kw = {"Bucket": self.buckets[role], "Prefix": prefix}
            if token:
                kw["ContinuationToken"] = token
            r = self.s3.list_objects_v2(**kw)
            self.meter.a()
            out += [(o["Key"], o["Size"]) for o in r.get("Contents", [])]
            if not r.get("IsTruncated"):
                return out
            token = r["NextContinuationToken"]

    def _delete(self, role, key):
        self.s3.delete_object(Bucket=self.buckets[role], Key=key)


def from_env() -> Storage:
    """R2 when its secrets are set; else a local folder (FF_LOCAL_STORAGE, default data/storage)."""
    if os.environ.get("R2_ENDPOINT"):
        return R2Storage.from_env()
    from .config import DATA
    return LocalStorage(Path(os.environ.get("FF_LOCAL_STORAGE") or DATA / "storage"))
