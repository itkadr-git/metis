#!/usr/bin/env python3
"""Local administration for codex-lb. Secret values are never printed."""

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.cookiejar import CookieJar
from pathlib import Path

BASE = os.environ.get("CODEX_LB_URL", "http://127.0.0.1:2455")
ROOT = Path(__file__).resolve().parent
SECRETS = ROOT / "secrets"
MIGRATIONS = ROOT / "migrations.json"


def public_account(account):
    fields = (
        "accountId",
        "alias",
        "planType",
        "status",
        "usage",
        "resetAtPrimary",
        "resetAtSecondary",
        "resetAtMonthly",
        "windowMinutesPrimary",
        "windowMinutesSecondary",
        "windowMinutesMonthly",
        "lastRefreshAt",
        "requestUsage",
        "additionalQuotas",
        "deactivationReason",
        "auth",
        "availableResetCredits",
    )
    return {key: account.get(key) for key in fields if key in account}


class Client:
    def __init__(self):
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, method, path, payload=None, data=None, content_type="application/json", key=None):
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode()
        if data is not None:
            headers["Content-Type"] = content_type
        if key is not None:
            headers["Authorization"] = "Bearer " + key
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=90) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            code = None
            try:
                body = json.loads(exc.read())
                detail = body.get("detail", body)
                code = detail.get("code") if isinstance(detail, dict) else None
            except Exception:
                pass
            raise RuntimeError(f"{method} {path}: HTTP {exc.code}" + (f", {code}" if code else "")) from None

    def login(self):
        password = (SECRETS / "admin-password").read_text().strip()
        result = self.request("POST", "/api/dashboard-auth/password/login", {"password": password})
        if not result.get("authenticated"):
            secret = (SECRETS / "admin-totp-secret").read_text().strip()
            remaining = 30 - time.time() % 30
            if remaining < 3:
                time.sleep(remaining + 0.1)
            key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
            counter = int(time.time()) // 30
            digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
            offset = digest[-1] & 15
            code = str((int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF) % 1000000).zfill(6)
            self.request("POST", "/api/dashboard-auth/totp/verify", {"code": code})
        session = self.request("GET", "/api/dashboard-auth/session")
        if not session.get("authenticated") or session.get("role") != "admin":
            raise RuntimeError("Dashboard administrator session was not established")
        return session

    def import_account(self, number):
        source_base = Path(os.environ.get("POOL_BASE", "/root/gateway/chatgpt-pool"))
        source = source_base / "pool" / f"acc{number}" / "auth.json"
        auth = json.loads(source.read_text())
        tokens = auth.get("tokens") or auth
        for field in ("id_token", "access_token", "refresh_token", "account_id"):
            if not tokens.get(field):
                raise RuntimeError(f"Source auth has no {field}")
        normalized = {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {key: tokens.get(key) for key in ("id_token", "access_token", "refresh_token", "account_id")},
            "last_refresh": dt.datetime.fromtimestamp(source.stat().st_mtime, dt.timezone.utc).isoformat(),
        }
        boundary = uuid.uuid4().hex
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="auth_json"; filename="auth.json"\r\n'
                "Content-Type: application/json\r\n\r\n"
            ).encode()
            + json.dumps(normalized).encode()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        result = self.request(
            "POST",
            "/api/accounts/import",
            data=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        account_id = result["accountId"]
        self.request("PUT", f"/api/accounts/{account_id}/alias", {"alias": f"pool-acc-{number}"})
        records = json.loads(MIGRATIONS.read_text()) if MIGRATIONS.exists() else []
        records = [
            record
            for record in records
            if not (
                record.get("sourceAccount") == number
                and record.get("sourceBase", "/root/gateway/chatgpt-pool") == str(source_base)
            )
        ]
        records.append(
            {
                "sourceAccount": number,
                "codexAccountId": account_id,
                "sourceBase": str(source_base),
                "importedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
        )
        fd = os.open(MIGRATIONS, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(records, stream, indent=2)
            stream.write("\n")
        print(
            json.dumps(
                {
                    "sourceAccount": number,
                    "codexAccountId": account_id,
                    "planType": result.get("planType"),
                    "status": result.get("status"),
                }
            )
        )

    def export_auth(self, account_id, target):
        result = self.request("POST", f"/api/accounts/{account_id}/export/auth")
        auth = result.get("codexAuthJson") or result.get("codex_auth_json")
        if not isinstance(auth, dict) or not auth.get("tokens", {}).get("refresh_token"):
            raise RuntimeError("Export response does not contain Codex auth")
        destination = Path(target).resolve()
        if ROOT not in destination.parents:
            raise RuntimeError("Export destination must be inside /root/gateway/codex-lb")
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(auth, stream)
            stream.write("\n")
        os.chmod(destination, 0o600)
        print(json.dumps({"exported": True, "accountId": account_id, "path": str(destination), "mode": "600"}))


def main(args):
    if not args:
        raise SystemExit("usage: admin.py import N | list [ID] | probe ID [MODEL] | usage-key | export-auth ID PATH")
    client = Client()
    command = args[0]
    if command == "usage-key":
        client.login()
        keys = client.request("GET", "/api/api-keys/")
        record = next((item for item in keys if item.get("name") == "Landman"), None)
        if record is None:
            raise RuntimeError("Landman API key record not found")
        print(
            json.dumps(
                {
                    "name": record.get("name"),
                    "active": record.get("isActive"),
                    "usage": record.get("usageSummary"),
                    "last_used_at": record.get("lastUsedAt"),
                },
                ensure_ascii=False,
            )
        )
        return
    client.login()
    if command == "import":
        client.import_account(int(args[1]))
    elif command == "list":
        accounts = client.request("GET", "/api/accounts").get("accounts", [])
        if len(args) > 1:
            accounts = [account for account in accounts if account.get("accountId") == args[1]]
        print(json.dumps([public_account(account) for account in accounts], ensure_ascii=False))
    elif command == "probe":
        payload = {"model": args[2]} if len(args) > 2 else None
        print(json.dumps(client.request("POST", f"/api/accounts/{args[1]}/probe", payload), ensure_ascii=False))
    elif command == "export-auth":
        client.export_auth(args[1], args[2])
    else:
        raise SystemExit(f"Unknown command: {command}")


if __name__ == "__main__":
    main(sys.argv[1:])
