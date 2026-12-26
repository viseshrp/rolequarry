"""Administrator-controlled save-only keys and rate limiting for browser captures.

Secret hashes live outside SQLite and Datasette in <private>/extension-keys.json (mode 0600).
Keys carry scope 'capture:write' only and never authorize crawler, reader, admin or delete routes.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

KEY_FILE = "extension-keys.json"
KEY_SCOPE = "capture:write"
KEY_RE = re.compile(r"^rqk_([0-9a-f]{16})_([A-Za-z0-9_-]{32,128})$")


def _utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _hash_secret(salt_hex, secret):
    salt = bytes.fromhex(salt_hex)
    return hmac.new(salt, secret.encode("ascii"), hashlib.sha256).hexdigest()


def _store_path(private_dir):
    return Path(private_dir) / KEY_FILE


def _load(private_dir):
    path = _store_path(private_dir)
    if not path.is_file():
        return {"version": 1, "keys": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise ValueError("Malformed extension key registry")
    return data


def _save(private_dir, data):
    directory = Path(private_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = _store_path(directory)
    tmp = directory / f".{KEY_FILE}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        os.chmod(target, 0o600)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def issue_key(private_dir, label="Chrome extension"):
    """Mint one revocable save-only installation key and store only its salted digest."""
    key_id = secrets.token_hex(8)
    secret = secrets.token_urlsafe(32)
    salt_hex = secrets.token_hex(32)
    digest_hex = _hash_secret(salt_hex, secret)
    data = _load(private_dir)
    record = {
        "id": key_id,
        "label": str(label or "Chrome extension").strip()[:120],
        "scope": KEY_SCOPE,
        "created_at": _utc_now(),
        "revoked_at": None,
        "salt_hex": salt_hex,
        "digest_hex": digest_hex,
    }
    data["keys"].append(record)
    _save(private_dir, data)
    token = f"rqk_{key_id}_{secret}"
    return {
        "id": key_id,
        "label": record["label"],
        "scope": KEY_SCOPE,
        "created_at": record["created_at"],
        "key": token,
    }


def list_keys(private_dir):
    """Return non-secret key metadata only."""
    data = _load(private_dir)
    return [
        {
            "id": item["id"],
            "label": item.get("label", ""),
            "scope": item.get("scope", KEY_SCOPE),
            "created_at": item.get("created_at", ""),
            "revoked_at": item.get("revoked_at"),
            "active": item.get("revoked_at") is None,
        }
        for item in data["keys"]
    ]


def revoke_key(private_dir, key_id):
    """Revoke a save-only key immediately by ID."""
    data = _load(private_dir)
    found = False
    now = _utc_now()
    for item in data["keys"]:
        if item["id"] == key_id:
            found = True
            if item.get("revoked_at") is None:
                item["revoked_at"] = now
    if not found:
        raise KeyError(f"Unknown key id: {key_id}")
    _save(private_dir, data)
    return True


def rotate_key(private_dir, label="Chrome extension", revoke_id=None):
    """Issue a fresh key and optionally revoke an older key ID."""
    issued = issue_key(private_dir, label=label)
    if revoke_id:
        revoke_key(private_dir, revoke_id)
    return issued


def verify_authorization(private_dir, authorization_header):
    """Verify Authorization: Bearer <save-only-key>.

    Returns (key_id, None) on success or (None, error_code) on failure.
    """
    if not authorization_header:
        return None, "auth_required"
    if isinstance(authorization_header, bytes):
        try:
            authorization_header = authorization_header.decode("ascii")
        except UnicodeDecodeError:
            return None, "auth_invalid"
    scheme, _, token = authorization_header.strip().partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None, "auth_invalid"
    match = KEY_RE.fullmatch(token.strip())
    if not match:
        return None, "auth_invalid"
    key_id, secret = match.group(1), match.group(2)
    try:
        data = _load(private_dir)
    except Exception:
        return None, "auth_invalid"
    for item in data["keys"]:
        if item.get("id") != key_id:
            continue
        if item.get("scope") != KEY_SCOPE:
            return None, "auth_invalid"
        expected = item.get("digest_hex", "")
        salt_hex = item.get("salt_hex", "")
        if not expected or not salt_hex:
            return None, "auth_invalid"
        actual = _hash_secret(salt_hex, secret)
        if not hmac.compare_digest(actual, expected):
            return None, "auth_invalid"
        if item.get("revoked_at") is not None:
            return None, "auth_revoked"
        return key_id, None
    return None, "auth_invalid"


class RateLimiter:
    """In-memory token-bucket rate limiter per key/client."""

    def __init__(self, capacity=60.0, refill_per_second=1.5):
        self.capacity = float(capacity)
        self.refill_per_second = float(refill_per_second)
        self._lock = threading.Lock()
        self._buckets = {}

    def allow(self, bucket_key, now=None):
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            tokens, last = self._buckets.get(bucket_key, (self.capacity, ts))
            elapsed = max(0.0, ts - last)
            tokens = min(self.capacity, tokens + elapsed * self.refill_per_second)
            if tokens < 1.0:
                retry_after = max(1, int((1.0 - tokens) / self.refill_per_second) + 1)
                self._buckets[bucket_key] = (tokens, ts)
                return False, retry_after
            self._buckets[bucket_key] = (tokens - 1.0, ts)
            if len(self._buckets) > 1024:
                oldest = sorted(self._buckets.items(), key=lambda kv: kv[1][1])[:256]
                for k, _ in oldest:
                    self._buckets.pop(k, None)
            return True, 0


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="Issue, inspect, rotate and revoke RoleQuarry extension save-only keys."
    )
    parser.add_argument(
        "--private",
        type=Path,
        default=Path("/private"),
        help="Private directory storing extension-keys.json (default: /private)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_issue = sub.add_parser("issue", help="Mint a new save-only key (printed once)")
    p_issue.add_argument("--label", default="Chrome extension")

    sub.add_parser("list", help="List key IDs and revocation status without secrets")

    p_rotate = sub.add_parser("rotate", help="Mint a replacement key and optionally revoke an old ID")
    p_rotate.add_argument("--label", default="Chrome extension")
    p_rotate.add_argument("--revoke", dest="revoke_id", default=None)

    p_revoke = sub.add_parser("revoke", help="Revoke a save-only key immediately")
    p_revoke.add_argument("key_id")

    p_verify = sub.add_parser("verify", help="Verify a key supplied on stdin")
    p_verify.add_argument("--stdin", action="store_true", default=True)

    args = parser.parse_args(argv)
    if args.command == "issue":
        result = issue_key(args.private, label=args.label)
        print(json.dumps(result, indent=2))
    elif args.command == "list":
        print(json.dumps({"keys": list_keys(args.private)}, indent=2))
    elif args.command == "rotate":
        result = rotate_key(args.private, label=args.label, revoke_id=args.revoke_id)
        print(json.dumps(result, indent=2))
    elif args.command == "revoke":
        try:
            revoke_key(args.private, args.key_id)
        except KeyError as exc:
            sys.exit(str(exc))
        print(json.dumps({"revoked": args.key_id}))
    elif args.command == "verify":
        token = sys.stdin.read().strip()
        key_id, err = verify_authorization(args.private, f"Bearer {token}")
        if err:
            print(json.dumps({"valid": False, "error": err}))
            sys.exit(1)
        print(json.dumps({"valid": True, "key_id": key_id, "scope": KEY_SCOPE}))


if __name__ == "__main__":
    main()
