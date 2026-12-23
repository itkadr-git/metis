"""Offline migration of legacy chatgpt-pool autologin state into the local store.

The helper reads a legacy pool base directory (``accounts.list``, ``creds/``,
``auto/``, ``browser/``) strictly read-only and writes only below an explicit
:class:`~app.modules.autologin.local.store.LocalAutologinStore` root. It is a
host-side rehearsal tool: no Docker, no systemd, no dashboard API, and no
implicit paths — both the legacy base and the target store root must be passed
explicitly, so a default run can never touch production data.

Secrets (passwords, TOTP secrets, refresh tokens, inbox values, the onlinesim
key) live in memory only while they are re-encrypted into the store's ``.enc``
payloads. Previews, reports, errors, and the migration manifest carry counts,
numbers, labels and state names — never credential values.

Legacy number stability: every legacy account number is pinned to its store
number in ``migration.json`` below the store root. Reruns reuse that mapping,
existing records matched by e-mail or label are linked instead of duplicated,
and a deleted target never releases its number for reuse.

CLI::

    python -m app.modules.autologin.migration preview \
        --source /backup/chatgpt-pool --target-root /tmp/autologin --key-file /tmp/key
    python -m app.modules.autologin.migration apply --source ... --target-root ... [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.store import LocalAutologinStore

MIGRATION_FILE = "migration.json"
MANIFEST_VERSION = 1
MAX_ACCOUNTS = 200
ERROR_LIMIT = 300

_CREDENTIAL_FIELDS = ("email", "password", "totp_secret", "refresh_token")
_SIGNIN_FIELDS = ("email", "password", "totp_secret")
_INBOX_KINDS = ("phone", "phone_replace", "sms_code", "country")
_LEGACY_ACTIVE_STATES = frozenset({"running", "need_phone", "need_sms_code", "need_help", "waiting_owner"})
_CDK_URL = "https://phone.cdkfast.com/cdk/{}"
_LINK_CODE_RE = re.compile(r"[A-Za-z0-9]+")
_SMS_SETTINGS_FIELDS = ("provider", "onlinesim_key", "onlinesim_country", "yescaptcha_key")


class AutologinMigrationError(Exception):
    """Value-free migration failure: the message never quotes legacy contents."""


class AutologinMigration:
    """Preview and apply the legacy pool -> local store migration."""

    def __init__(self, source: Path, store: LocalAutologinStore) -> None:
        self.source = source
        self.store = store

    # ------------------------------------------------------------------ paths

    def _guard_paths(self) -> None:
        source = self.source.resolve()
        target = self.store.root.resolve()
        if source == target or source in target.parents or target in source.parents:
            raise AutologinMigrationError("Legacy base and store root must be separate directories")
        if not source.is_dir():
            raise AutologinMigrationError("Legacy base directory does not exist")

    # ---------------------------------------------------------------- readers

    @staticmethod
    def _read_object(path: Path) -> tuple[dict[str, Any] | None, str]:
        """Return (data, status); status is ok|missing|malformed|unreadable."""
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, "missing"
        except (OSError, UnicodeDecodeError):
            return None, "unreadable"
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return None, "malformed"
        if not isinstance(value, dict):
            return None, "malformed"
        return value, "ok"

    def _accounts(self) -> tuple[list[tuple[int, str]], int]:
        """Parse accounts.list (N<TAB>label); malformed and duplicate lines are counted, never quoted."""
        try:
            text = (self.source / "accounts.list").read_text(encoding="utf-8")
        except FileNotFoundError:
            return [], 0
        except (OSError, UnicodeDecodeError) as exc:
            raise AutologinMigrationError("Legacy accounts.list cannot be read") from exc
        entries: dict[int, str] = {}
        malformed = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            head, _, label = line.partition("\t")
            try:
                n = int(head.strip())
            except ValueError:
                malformed += 1
                continue
            if n in entries:
                malformed += 1
                continue
            entries[n] = label.strip()
        return sorted(entries.items())[:MAX_ACCOUNTS], malformed

    def _credentials(self, n: int) -> tuple[dict[str, Any] | None, str]:
        return self._read_object(self.source / "creds" / f"acc{n}.json")

    def _state(self, n: int) -> dict[str, Any]:
        data, _status = self._read_object(self.source / "auto" / f"acc{n}.json")
        return data or {}

    def _inbox(self, n: int) -> dict[str, Any]:
        data, _status = self._read_object(self.source / "creds" / f"acc{n}.inbox.json")
        return data or {}

    def _queue(self) -> list[dict[str, Any]]:
        data, _status = self._read_object(self.source / "auto" / "queue.json")
        items = data.get("items") if data else None
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict) and isinstance(item.get("n"), int)]

    def _keep_profile(self, n: int) -> bool:
        return (self.source / "browser" / f"acc{n}" / ".keep-profile").exists()

    # --------------------------------------------------------------- manifest

    def _manifest_path(self) -> Path:
        return self.store.root / MIGRATION_FILE

    def _load_manifest(self, source: Path) -> dict[str, Any]:
        data, _status = self._read_object(self._manifest_path())
        if not data:
            return {}
        try:
            version = int(data.get("version", 0))
        except (TypeError, ValueError):
            version = 0
        if version != MANIFEST_VERSION:
            raise AutologinMigrationError("Migration manifest version is not supported")
        recorded = data.get("source")
        if recorded and recorded != str(source):
            raise AutologinMigrationError("Migration manifest belongs to another legacy base")
        return data

    def _save_manifest(self, manifest: dict[str, Any], source: Path) -> None:
        manifest["version"] = MANIFEST_VERSION
        manifest["source"] = str(source)
        manifest["updated"] = time.time()
        _atomic_write_json(self._manifest_path(), manifest)

    # ---------------------------------------------------------------- preview

    def preview(self) -> dict[str, Any]:
        """Counts and per-record markers only: no credential value is included."""
        source = self.source.resolve()
        self._guard_paths()
        accounts, malformed = self._accounts()
        manifest = self._load_manifest(source)
        raw = manifest.get("accounts")
        mapping = dict(raw) if isinstance(raw, dict) else {}
        queued = {int(item["n"]) for item in self._queue()}
        records: list[dict[str, Any]] = []
        counts = {
            "with_credentials": 0,
            "credentials_complete": 0,
            "credentials_malformed": 0,
            "refresh_tokens": 0,
            "queued": 0,
            "legacy_active": 0,
            "legacy_failed": 0,
            "inbox_values": 0,
            "keep_profiles": 0,
        }
        for n, label in accounts:
            creds, status = self._credentials(n)
            fields = {field: bool(creds.get(field)) for field in _CREDENTIAL_FIELDS} if creds else {}
            complete = bool(creds) and all(fields[field] for field in _SIGNIN_FIELDS)
            state = str(self._state(n).get("state") or "idle")
            inbox_values = sum(1 for kind in _INBOX_KINDS if self._inbox(n).get(kind))
            pinned = mapping.get(str(n))
            target = None
            if isinstance(pinned, dict):
                try:
                    target = int(pinned["n"])
                except (KeyError, TypeError, ValueError):
                    target = None
            record = {
                "n": n,
                "label": label,
                "target": target,
                "state": state,
                "credentials": status,
                "fields": fields,
                "complete": complete,
                "queued": n in queued,
                "inbox_values": inbox_values,
                "keep_profile": self._keep_profile(n),
            }
            records.append(record)
            counts["with_credentials"] += int(status == "ok" and any(fields.values()))
            counts["credentials_complete"] += int(complete)
            counts["credentials_malformed"] += int(status in ("malformed", "unreadable"))
            counts["refresh_tokens"] += int(bool(fields.get("refresh_token")))
            counts["queued"] += int(n in queued)
            counts["legacy_active"] += int(state in _LEGACY_ACTIVE_STATES)
            counts["legacy_failed"] += int(state == "failed")
            counts["inbox_values"] += inbox_values
            counts["keep_profiles"] += int(self._keep_profile(n))
        return {
            "source": str(source),
            "target": str(self.store.root),
            "accounts": len(accounts),
            "lines_malformed": malformed,
            "mapped": len(mapping),
            "existing_records": len(self.store.list_accounts()),
            "sms_settings": self._sms_source_summary(),
            "sms_links": self._sms_links_summary(),
            "counts": counts,
            "records": records,
        }

    def _sms_source_summary(self) -> dict[str, Any]:
        data, status = self._read_object(self.source / "auto" / "sms_settings.json")
        present = bool(data) and status == "ok" and any(data.get(field) for field in _SMS_SETTINGS_FIELDS)
        return {
            "present": present,
            "provider": str(data.get("provider")) if present else None,
            "onlinesim_key": bool(data.get("onlinesim_key")) if present else False,
        }

    def _sms_links_summary(self) -> dict[str, Any]:
        data, status = self._read_object(self.source / "auto" / "sms_links.json")
        links = data.get("links") if isinstance(data, dict) and status == "ok" else None
        if not isinstance(links, list):
            return {"present": False, "total": 0, "free": 0}
        entries = [link for link in links if isinstance(link, dict)]
        return {
            "present": True,
            "total": len(entries),
            "free": sum(str(link.get("status", "free")) == "free" for link in entries),
        }

    # ------------------------------------------------------------------ apply

    def apply(self) -> dict[str, Any]:
        """Migrate records read-only over the legacy base; safe to rerun."""
        source = self.source.resolve()
        self._guard_paths()
        accounts, _malformed = self._accounts()
        manifest = self._load_manifest(source)
        raw = manifest.get("accounts")
        mapping = dict(raw) if isinstance(raw, dict) else {}
        result = self._result(len(accounts))
        taken: set[int] = set()
        targets: dict[int, int] = {}
        for n, label in accounts:
            target = self._migrate_record(n, label, mapping, result, taken)
            if target is not None:
                targets[n] = target
        self._migrate_queue(targets, result)
        self._migrate_sms(manifest, result)
        manifest["accounts"] = mapping
        self._save_manifest(manifest, source)
        result["mapped"] = len(mapping)
        return result

    @staticmethod
    def _result(accounts: int) -> dict[str, Any]:
        return {
            "accounts": accounts,
            "created": 0,
            "linked": 0,
            "reused": 0,
            "purged": 0,
            "credentials_saved": 0,
            "credentials_filled": 0,
            "credentials_rejected": 0,
            "state_migrated": 0,
            "state_kept": 0,
            "onboarding_pending": 0,
            "keep_profiles": 0,
            "queued": 0,
            "queue_skipped": 0,
            "inbox_values": 0,
            "inbox_rejected": 0,
            "sms_settings": False,
            "sms_links_added": 0,
            "sms_links_skipped": 0,
            "errors": [],
            "skipped": [],
        }

    def _migrate_record(
        self,
        n: int,
        label: str,
        mapping: dict[str, Any],
        result: dict[str, Any],
        taken: set[int],
    ) -> int | None:
        creds, status = self._credentials(n)
        email = str(creds.get("email") or "").strip() if creds else ""
        pinned = mapping.get(str(n))
        entry: dict[str, Any] | None = None
        if isinstance(pinned, dict):
            try:
                target = int(pinned["n"])
            except (KeyError, TypeError, ValueError):
                target = 0
            account = self.store.get_account(target) if target >= 1 else None
            if account is not None:
                if self.store.supported_provider(account) != "openai":
                    result["skipped"].append({"n": n, "target": target, "reason": "другой провайдер целевой записи"})
                    return None
                entry = pinned
                taken.add(target)
                result["reused"] += 1
            else:
                # The mapped store record was deleted on this side: the pinned
                # number stays reserved, so a rerun cannot reallocate it.
                result["purged"] += 1
                result["skipped"].append({"n": n, "reason": "целевая запись удалена; номер не переиспользуется"})
                return None
        else:
            target = self._find_existing(email, label, taken)
            if target is not None:
                taken.add(target)
                result["linked"] += 1
            else:
                fallback = (email or label or f"pool acc {n}")[:80]
                try:
                    target = self.store.create_account(fallback or f"pool acc {n}")
                except ValueError as exc:
                    result["errors"].append({"n": n, "target": None, "reason": str(exc)})
                    return None
                taken.add(target)
                result["created"] += 1
                if email:
                    self.store.set_account_email(target, email)
            entry = {"n": target, "label": (label or email or f"pool acc {n}")[:80], "email": email or None}
            mapping[str(n)] = entry
        self._merge_credentials(n, target, creds, status, result)
        if not entry.get("state"):
            self._migrate_state(n, target, result)
            entry["state"] = True
        self._migrate_marker(target, creds, status, result)
        if not entry.get("inbox"):
            self._migrate_inbox(n, target, result)
            entry["inbox"] = True
        if self._keep_profile(n):
            self.store.keep_profile(target)
            result["keep_profiles"] += 1
        return target

    def _find_existing(self, email: str, label: str, taken: set[int]) -> int | None:
        wanted_email = email.strip().lower()
        if wanted_email:
            for account in self.store.list_accounts():
                n = int(account["n"])
                if n in taken or self.store.supported_provider(account) != "openai":
                    continue
                candidates = (str(account.get("email") or ""), str(self.store.load_credentials(n).get("email") or ""))
                if any(value.strip().lower() == wanted_email for value in candidates if value.strip()):
                    return n
        wanted_label = label.strip().lower()
        if wanted_label:
            for account in self.store.list_accounts():
                n = int(account["n"])
                if n in taken or self.store.supported_provider(account) != "openai":
                    continue
                if str(account.get("label") or "").strip().lower() == wanted_label:
                    return n
        return None

    def _merge_credentials(
        self, n: int, target: int, creds: dict[str, Any] | None, status: str, result: dict[str, Any]
    ) -> None:
        if status in ("malformed", "unreadable"):
            result["credentials_rejected"] += 1
            result["errors"].append({"n": n, "target": target, "reason": "данные входа не читаются"})
            return
        if not creds:
            return
        current = self.store.load_credentials(target)
        payload = {
            field: creds[field]
            for field in _CREDENTIAL_FIELDS
            if creds.get(field) not in (None, "") and not current.get(field)
        }
        if not payload:
            return
        try:
            self.store.save_credentials(target, **payload)
        except ValueError as exc:
            result["credentials_rejected"] += 1
            result["errors"].append({"n": n, "target": target, "reason": str(exc)})
            return
        if current:
            result["credentials_filled"] += 1
        else:
            result["credentials_saved"] += 1

    def _migrate_state(self, n: int, target: int, result: dict[str, Any]) -> None:
        state = self._state(n)
        current = self.store.load_state(target)
        if current.get("state") or current.get("updated"):
            # The operator (or a later sign-in) already owns this state file.
            result["state_kept"] += 1
            return
        legacy_state = str(state.get("state") or "idle")
        fields: dict[str, Any] = {
            "failures": _coerce_int(state.get("failures")),
            "halt": bool(state.get("halt")),
            "last_attempt": _coerce_float(state.get("last_attempt")),
        }
        if legacy_state in _LEGACY_ACTIVE_STATES or legacy_state == "failed":
            # Live sign-ins cannot survive the hop: they park and wait for the
            # operator (or the queue) instead of pretending to still run. A
            # legacy "done" only proves the old pool refreshed its tokens, so
            # it stays idle here until onboarding really happens.
            fields["state"] = "parked" if legacy_state in _LEGACY_ACTIVE_STATES else "failed"
            fields["step"] = state.get("step")
            error = state.get("error")
            if isinstance(error, str) and error.strip():
                fields["error"] = error.strip()[:ERROR_LIMIT]
        self.store.save_state(target, **fields)
        result["state_migrated"] += 1

    def _migrate_marker(self, target: int, creds: dict[str, Any] | None, status: str, result: dict[str, Any]) -> None:
        if self.store.view_onboarding(target):
            return
        if status != "ok" or not creds or not all(creds.get(field) for field in _SIGNIN_FIELDS):
            return
        if not self.store.credentials_complete(target):
            return
        self.store.mark_onboarding(target, "pending")
        result["onboarding_pending"] += 1

    def _migrate_inbox(self, n: int, target: int, result: dict[str, Any]) -> None:
        inbox = self._inbox(n)
        for kind in _INBOX_KINDS:
            value = inbox.get(kind)
            if value in (None, ""):
                continue
            try:
                self.store.put_inbox(target, kind, str(value))
            except ValueError as exc:
                result["inbox_rejected"] += 1
                result["errors"].append({"n": n, "target": target, "reason": str(exc)})
                continue
            result["inbox_values"] += 1

    def _migrate_queue(self, targets: dict[int, int], result: dict[str, Any]) -> None:
        """Re-enqueue in legacy order; only records with complete sign-in data."""
        for item in self._queue():
            target = targets.get(int(item["n"]))
            if target is None:
                continue
            if not self.store.credentials_complete(target):
                result["queue_skipped"] += 1
                result["skipped"].append(
                    {"n": int(item["n"]), "target": target, "reason": "данные входа неполны; в очередь не добавлена"}
                )
                continue
            self.store.enqueue(target, now=_coerce_float(item.get("added")) or None)
            result["queued"] += 1

    def _migrate_sms(self, manifest: dict[str, Any], result: dict[str, Any]) -> None:
        if not manifest.get("sms"):
            data, status = self._read_object(self.source / "auto" / "sms_settings.json")
            if status == "ok" and data and any(data.get(field) for field in _SMS_SETTINGS_FIELDS):
                try:
                    self.store.update_sms_settings(
                        provider=data.get("provider"),
                        onlinesim_key=data.get("onlinesim_key"),
                        onlinesim_country=data.get("onlinesim_country"),
                        yescaptcha_key=data.get("yescaptcha_key"),
                    )
                except ValueError as exc:
                    result["errors"].append({"n": None, "target": None, "reason": str(exc)})
                else:
                    result["sms_settings"] = True
                    manifest["sms"] = True
        if not manifest.get("links"):
            data, status = self._read_object(self.source / "auto" / "sms_links.json")
            links = data.get("links") if isinstance(data, dict) and status == "ok" else None
            if not isinstance(links, list):
                return
            free: list[str] = []
            spent = 0
            for link in links:
                code = str(link.get("code") or "") if isinstance(link, dict) else ""
                free_status = isinstance(link, dict) and str(link.get("status", "free")) == "free"
                if free_status and _LINK_CODE_RE.fullmatch(code):
                    free.append(code)
                else:
                    spent += 1
            if free:
                try:
                    added = self.store.add_sms_links("\n".join(_CDK_URL.format(code) for code in free))
                except ValueError as exc:
                    result["errors"].append({"n": None, "target": None, "reason": str(exc)})
                    return
                result["sms_links_added"] = int(added["added"])
            result["sms_links_skipped"] = spent
            manifest["links"] = True


def _coerce_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _coerce_float(value: Any) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    path.chmod(0o600)


# ---------------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline migration of legacy chatgpt-pool autologin state into the local Metis store.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("preview", "Count migratable records without secret values and without writing the store."),
        ("apply", "Migrate records into the store; safe to rerun."),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--source", type=Path, required=True, help="Legacy pool base directory (read-only).")
        command.add_argument(
            "--target-root", type=Path, required=True, help="LocalAutologinStore root below the Metis data directory."
        )
        command.add_argument(
            "--key-file", type=Path, default=None, help="Metis encryption key file; default key if omitted."
        )
        command.add_argument("--json", action="store_true", help="Print the machine-readable report.")
    return parser


def _run(args: argparse.Namespace) -> dict[str, Any]:
    encryptor = TokenEncryptor(key_file=args.key_file) if args.key_file else TokenEncryptor()
    store = LocalAutologinStore(args.target_root, encryptor)
    migration = AutologinMigration(args.source, store)
    return migration.preview() if args.command == "preview" else migration.apply()


def _print_report(report: dict[str, Any]) -> None:
    for key in ("source", "target", "accounts", "lines_malformed", "mapped", "existing_records"):
        print(f"{key}: {report.get(key)}")
    for key, value in (report.get("counts") or {}).items():
        print(f"{key}: {value}")
    errors = report.get("errors") or []
    if errors:
        print(f"errors: {len(errors)}")
    for entry in errors:
        print(f"  acc{entry.get('n')}: {entry.get('reason')}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        report = _run(args)
    except AutologinMigrationError as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
