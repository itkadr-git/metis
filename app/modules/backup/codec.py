"""Versioned, bounded JSON codec for account/provider-account/settings backups.

The codec is pure: it never opens a database session, never reads settings,
and never decrypts anything. Encrypted credential blobs travel as base64
wrapper objects so the payload preserves ciphertext verbatim; a plaintext
string where ciphertext is required is a validation error, which keeps
plaintext secrets out of backup documents by construction.

Structure (schema ``metis-account-backup`` version 1)::

    {
      "schema": "metis-account-backup",
      "version": 1,
      "manifest": {
        "created_at": "2026-01-01T00:00:00+00:00",
        "counts": {
          "accounts": 2, "settings": 1,
          "provider_accounts": 1, "provider_activations": 1
        },
        "encryption_key_fingerprint": "sha256:<hex>" | null
      },
      "accounts": [ {<restorable account column>: value, ...}, ... ],
      "provider_accounts": [ {<restorable provider account column>: value, ...}, ... ],
      "provider_activations": [ {<restorable activation column>: value, ...}, ... ],
      "settings": {<restorable settings column>: value, ...} | null
    }

The ``provider_accounts`` and ``provider_activations`` lists and their
manifest counts are each optional together with their count, so historical
version-1 documents retain their original restore behavior. Activation rows
carry no credential column at all: they are pure declared-state records under
a provider-account identity, so nothing on them is encrypted and nothing can
leak plaintext secret material.

Decoding is fail-closed: unknown fields, unknown versions, count mismatches,
missing required columns, wrong value types and oversized strings are all
rejected before any caller can act on the document.
"""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, cast

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.orm.mapper import Mapper

from app.db.models import Account, DashboardSettings, ProviderAccount, ProviderActivation
from app.modules.account_providers.registry import DEFAULT_REGISTRY
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
from app.modules.backup.errors import BackupError, BackupValidationError

BACKUP_SCHEMA_NAME = "metis-account-backup"
BACKUP_SCHEMA_VERSION = 1

# Payload bounds. The byte bound is checked before JSON parsing so a hostile
# or accidental huge document is rejected without building Python objects;
# the account bound caps restore work per invocation.
DEFAULT_MAX_BACKUP_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_ACCOUNTS = 1000
DEFAULT_MAX_PROVIDER_ACCOUNTS = 1000
DEFAULT_MAX_PROVIDER_ACTIVATIONS = 1000
_MAX_STRING_CHARS = 16384
_MAX_B64_CHARS = 65536

_BYTES_FIELD_ENC = "base64"

# Provider-neutral account data: identity, encrypted credentials, operator
# configuration and lifecycle status. Runtime/operational columns are
# deliberately excluded (they are not portable state):
# - created_at: target-local row creation time (server default).
# - reset_at / blocked_at: live rate-limit/quota markers.
# - delete_requested_at / delete_history_requested: pending-deletion markers.
#   A restore must never resurrect a deletion request; the restore path
#   additionally clears both markers on rows it touches.
_ACCOUNT_BACKUP_COLUMNS: tuple[str, ...] = (
    "id",
    "chatgpt_account_id",
    "chatgpt_user_id",
    "codex_installation_id",
    "email",
    "alias",
    "subscription_expires_on",
    "seller_url",
    "workspace_id",
    "workspace_label",
    "seat_type",
    "plan_type",
    "routing_policy",
    "access_token_encrypted",
    "refresh_token_encrypted",
    "id_token_encrypted",
    "last_refresh",
    "status",
    "deactivation_reason",
    "limit_warmup_enabled",
    "security_work_authorized",
)

_ACCOUNT_CREDENTIAL_COLUMNS = frozenset({"access_token_encrypted", "refresh_token_encrypted", "id_token_encrypted"})

_PROVIDER_ACCOUNT_BACKUP_COLUMNS: tuple[str, ...] = (
    "provider_key",
    "account_key",
    "email",
    "display_name",
    "identity_subject",
    "owner_user_id",
    "state",
    "access_token_encrypted",
    "refresh_token_encrypted",
    "id_token_encrypted",
    "last_refresh",
    "access_expires_at",
    "provider_project_id",
)
_PROVIDER_ACCOUNT_IDENTITY_COLUMNS = frozenset({"provider_key", "account_key"})
_PROVIDER_ACCOUNT_STATES = frozenset(state.value for state in ProviderAccountState)

# Activation rows are pure declared-state records: identity triple plus the
# activation state. Timestamps are target-local (server defaults) and there is
# no credential column to carry.
_PROVIDER_ACTIVATION_BACKUP_COLUMNS: tuple[str, ...] = (
    "provider_key",
    "account_key",
    "program",
    "state",
)
_PROVIDER_ACTIVATION_IDENTITY_COLUMNS = frozenset({"provider_key", "account_key", "program"})
_PROVIDER_ACTIVATION_STATES = frozenset(state.value for state in ProviderActivationState)

_SETTINGS_EXCLUDED_COLUMNS = frozenset({"id"})


def _mapper_column_attrs(model: type[Any]) -> list[Any]:
    mapper: Mapper[Any] = cast("Mapper[Any]", sqlalchemy_inspect(model).mapper)
    return list(mapper.column_attrs)


def _column_nullable(attr: Any) -> bool:
    return bool(attr.columns[0].nullable)


def _column_python_type(attr: Any) -> type[Any] | None:
    try:
        return attr.columns[0].type.python_type
    except (NotImplementedError, IndexError):
        return None


def _settings_backup_columns() -> tuple[str, ...]:
    """All dashboard settings columns except the fixed singleton ``id``.

    Derived from the mapper so future settings columns are covered
    automatically; auth/bootstrap/session state is restored faithfully because
    an operational restore targets the same instance or one migrated with the
    same encryption key (enforced by the manifest fingerprint).
    """
    return tuple(
        attr.key for attr in _mapper_column_attrs(DashboardSettings) if attr.key not in _SETTINGS_EXCLUDED_COLUMNS
    )


def _account_attr_map() -> dict[str, Any]:
    return {attr.key: attr for attr in _mapper_column_attrs(Account)}


def _settings_attr_map() -> dict[str, Any]:
    return {attr.key: attr for attr in _mapper_column_attrs(DashboardSettings)}


def _provider_account_attr_map() -> dict[str, Any]:
    return {attr.key: attr for attr in _mapper_column_attrs(ProviderAccount)}


def _provider_activation_attr_map() -> dict[str, Any]:
    return {attr.key: attr for attr in _mapper_column_attrs(ProviderActivation)}


def _required_row_fields(attr_map: dict[str, Any], columns: tuple[str, ...]) -> set[str]:
    return {key for key in columns if key in attr_map and not _column_nullable(attr_map[key])}


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return {"enc": _BYTES_FIELD_ENC, "data": b64encode(value).decode("ascii")}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise BackupError(f"column value of unsupported type {type(value).__name__} cannot be serialized")


def _decode_bytes_value(value: object, path: str) -> bytes:
    if isinstance(value, str):
        # A bare string in a binary column is most plausibly plaintext
        # credential material; refuse it instead of encoding it into the
        # restored row.
        raise BackupValidationError(
            f"{path}: plaintext values are not accepted for encrypted columns; expected a base64 ciphertext wrapper",
        )
    if not isinstance(value, dict):
        raise BackupValidationError(f"{path}: expected a base64 ciphertext wrapper object")
    if set(value) != {"enc", "data"}:
        raise BackupValidationError(f"{path}: wrapper must contain exactly 'enc' and 'data' keys")
    if value["enc"] != _BYTES_FIELD_ENC:
        raise BackupValidationError(f"{path}: unsupported wrapper encoding {value['enc']!r}")
    data = value["data"]
    if not isinstance(data, str):
        raise BackupValidationError(f"{path}: wrapper 'data' must be a base64 string")
    if len(data) > _MAX_B64_CHARS:
        raise BackupValidationError(f"{path}: base64 data exceeds the {_MAX_B64_CHARS} character bound")
    try:
        return b64decode(data, validate=True)
    except (ValueError, TypeError) as exc:
        raise BackupValidationError(f"{path}: invalid base64 data") from exc


def _decode_typed_value(attr: Any, value: object, path: str) -> Any:
    python_type = _column_python_type(attr)
    if value is None:
        if not _column_nullable(attr):
            raise BackupValidationError(f"{path}: column does not allow null")
        return None
    if python_type is None:
        return value
    if python_type is bytes:
        return _decode_bytes_value(value, path)
    if isinstance(python_type, type) and issubclass(python_type, Enum):
        if not isinstance(value, str):
            raise BackupValidationError(f"{path}: expected a string enum value")
        try:
            return python_type(value)
        except ValueError as exc:
            raise BackupValidationError(f"{path}: unknown enum value") from exc
    if python_type is datetime:
        if not isinstance(value, str):
            raise BackupValidationError(f"{path}: expected an ISO datetime string")
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise BackupValidationError(f"{path}: invalid ISO datetime") from exc
    if python_type is date:
        if not isinstance(value, str):
            raise BackupValidationError(f"{path}: expected an ISO date string")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise BackupValidationError(f"{path}: invalid ISO date") from exc
    if python_type is bool:
        if not isinstance(value, bool):
            raise BackupValidationError(f"{path}: expected a boolean")
        return value
    if python_type is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise BackupValidationError(f"{path}: expected an integer")
        return value
    if python_type is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BackupValidationError(f"{path}: expected a number")
        return float(value)
    if python_type is str:
        if not isinstance(value, str):
            raise BackupValidationError(f"{path}: expected a string")
        if len(value) > _MAX_STRING_CHARS:
            raise BackupValidationError(f"{path}: string exceeds the {_MAX_STRING_CHARS} character bound")
        return value
    return value


def _decode_row(
    raw_row: object,
    attr_map: dict[str, Any],
    required: set[str],
    path: str,
    allowed: tuple[str, ...],
) -> dict[str, Any]:
    if not isinstance(raw_row, dict):
        raise BackupValidationError(f"{path}: expected an object")
    unknown = sorted(set(raw_row) - set(allowed))
    if unknown:
        raise BackupValidationError(f"{path}: unknown field(s) {', '.join(unknown)}")
    missing = sorted(required - set(raw_row))
    if missing:
        raise BackupValidationError(f"{path}: missing required field(s) {', '.join(missing)}")
    return {key: _decode_typed_value(attr_map[key], value, f"{path}.{key}") for key, value in raw_row.items()}


def _decode_provider_account_row(raw_row: object, index: int) -> dict[str, Any]:
    path = f"provider_accounts[{index}]"
    decoded = _decode_row(
        raw_row,
        _provider_account_attr_map(),
        required=_required_provider_account_fields(),
        path=path,
        allowed=_PROVIDER_ACCOUNT_BACKUP_COLUMNS,
    )
    account_key = cast("str", decoded["account_key"])
    provider_key = cast("str", decoded["provider_key"])
    if not account_key:
        raise BackupValidationError(f"{path}.account_key: expected a non-empty account key")
    if DEFAULT_REGISTRY.find(provider_key) is None:
        raise BackupValidationError(f"{path}.provider_key: unknown provider key {provider_key!r}")
    if decoded["state"] not in _PROVIDER_ACCOUNT_STATES:
        raise BackupValidationError(f"{path}.state: undeclared lifecycle state {decoded['state']!r}")
    return decoded


def _decode_provider_activation_row(raw_row: object, index: int) -> dict[str, Any]:
    path = f"provider_activations[{index}]"
    decoded = _decode_row(
        raw_row,
        _provider_activation_attr_map(),
        required=_required_provider_activation_fields(),
        path=path,
        allowed=_PROVIDER_ACTIVATION_BACKUP_COLUMNS,
    )
    provider_key = cast("str", decoded["provider_key"])
    account_key = cast("str", decoded["account_key"])
    program = cast("str", decoded["program"])
    if not account_key:
        raise BackupValidationError(f"{path}.account_key: expected a non-empty account key")
    if not program:
        raise BackupValidationError(f"{path}.program: expected a non-empty program key")
    descriptor = DEFAULT_REGISTRY.find(provider_key)
    if descriptor is None:
        raise BackupValidationError(f"{path}.provider_key: unknown provider key {provider_key!r}")
    if program not in {declared.value for declared in descriptor.activation_programs}:
        raise BackupValidationError(
            f"{path}.program: provider {provider_key!r} does not declare activation program {program!r}"
        )
    if decoded["state"] not in _PROVIDER_ACTIVATION_STATES:
        raise BackupValidationError(f"{path}.state: undeclared activation state {decoded['state']!r}")
    return decoded


@dataclass(slots=True)
class BackupManifest:
    created_at: str
    account_count: int
    settings_present: bool
    encryption_key_fingerprint: str | None
    provider_account_count: int = 0
    provider_activation_count: int = 0


@dataclass(slots=True)
class BackupDocument:
    manifest: BackupManifest
    accounts: list[dict[str, Any]]
    settings: dict[str, Any] | None
    provider_accounts: list[dict[str, Any]] = field(default_factory=list)
    provider_activations: list[dict[str, Any]] = field(default_factory=list)


def encode_backup_document(
    *,
    accounts: Iterable[Account],
    settings: DashboardSettings | None,
    encryption_key_fingerprint: str | None,
    provider_accounts: Iterable[ProviderAccount] = (),
    provider_activations: Iterable[ProviderActivation] = (),
    created_at: datetime | None = None,
) -> dict[str, Any]:
    """Build the backup document structure from loaded ORM rows.

    Values are read as loaded; credentials stay encrypted bytes and are
    serialized as base64 wrappers. Never decrypts.
    """
    encoded_accounts = [
        {key: _encode_value(getattr(account, key)) for key in _ACCOUNT_BACKUP_COLUMNS} for account in accounts
    ]
    encoded_provider_accounts = [
        {key: _encode_value(getattr(row, key)) for key in _PROVIDER_ACCOUNT_BACKUP_COLUMNS} for row in provider_accounts
    ]
    encoded_provider_activations = [
        {key: _encode_value(getattr(row, key)) for key in _PROVIDER_ACTIVATION_BACKUP_COLUMNS}
        for row in provider_activations
    ]
    encoded_settings: dict[str, Any] | None = None
    if settings is not None:
        encoded_settings = {
            attr.key: _encode_value(getattr(settings, attr.key))
            for attr in _mapper_column_attrs(DashboardSettings)
            if attr.key not in _SETTINGS_EXCLUDED_COLUMNS
        }
        # Keep the allowlist authoritative: drop anything not backed up.
        encoded_settings = {
            key: value for key, value in encoded_settings.items() if key in set(_settings_backup_columns())
        }
    manifest_created_at = (created_at or datetime.now(timezone.utc)).isoformat()
    return {
        "schema": BACKUP_SCHEMA_NAME,
        "version": BACKUP_SCHEMA_VERSION,
        "manifest": {
            "created_at": manifest_created_at,
            "counts": {
                "accounts": len(encoded_accounts),
                "settings": 1 if encoded_settings is not None else 0,
                "provider_accounts": len(encoded_provider_accounts),
                "provider_activations": len(encoded_provider_activations),
            },
            "encryption_key_fingerprint": encryption_key_fingerprint,
        },
        "accounts": encoded_accounts,
        "provider_accounts": encoded_provider_accounts,
        "provider_activations": encoded_provider_activations,
        "settings": encoded_settings,
    }


def serialize_backup_document(document: dict[str, Any]) -> bytes:
    """Serialize a document to deterministic compact JSON bytes."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def decode_backup_document(
    raw: bytes | str,
    *,
    max_bytes: int = DEFAULT_MAX_BACKUP_BYTES,
    max_accounts: int = DEFAULT_MAX_ACCOUNTS,
    max_provider_accounts: int = DEFAULT_MAX_PROVIDER_ACCOUNTS,
    max_provider_activations: int = DEFAULT_MAX_PROVIDER_ACTIVATIONS,
) -> BackupDocument:
    """Parse and fully validate a backup payload without touching the database."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > max_bytes:
        raise BackupValidationError(f"backup payload exceeds the {max_bytes} byte bound")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise BackupValidationError("backup payload is not valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise BackupValidationError("backup payload is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise BackupValidationError("backup payload must be a JSON object")

    legacy_top_level = {"schema", "version", "manifest", "accounts", "settings"}
    optional_sections = {"provider_accounts", "provider_activations"}
    if not legacy_top_level <= set(parsed) or set(parsed) - legacy_top_level - optional_sections:
        raise BackupValidationError(
            f"backup payload must contain exactly {', '.join(sorted(legacy_top_level))} keys "
            "plus each optional section (provider_accounts, provider_activations) together with its count",
        )
    if parsed["schema"] != BACKUP_SCHEMA_NAME:
        raise BackupValidationError(f"backup schema must be {BACKUP_SCHEMA_NAME!r}")
    if parsed["version"] != BACKUP_SCHEMA_VERSION:
        raise BackupValidationError(f"unsupported backup version {parsed['version']!r}")

    raw_manifest = parsed["manifest"]
    if not isinstance(raw_manifest, dict):
        raise BackupValidationError("manifest: expected an object")
    expected_manifest_keys = {"created_at", "counts", "encryption_key_fingerprint"}
    if set(raw_manifest) != expected_manifest_keys:
        raise BackupValidationError(
            f"manifest must contain exactly {', '.join(sorted(expected_manifest_keys))} keys",
        )
    created_at = raw_manifest["created_at"]
    if not isinstance(created_at, str) or not created_at:
        raise BackupValidationError("manifest.created_at: expected a non-empty ISO datetime string")
    try:
        datetime.fromisoformat(created_at)
    except ValueError as exc:
        raise BackupValidationError("manifest.created_at: invalid ISO datetime") from exc

    raw_counts = raw_manifest["counts"]
    if (
        not isinstance(raw_counts, dict)
        or not {"accounts", "settings"} <= set(raw_counts)
        or set(raw_counts) - {"accounts", "settings", "provider_accounts", "provider_activations"}
    ):
        raise BackupValidationError(
            "manifest.counts must contain exactly 'accounts' and 'settings' keys "
            "plus provider_accounts/provider_activations when the document carries those sections",
        )
    if ("provider_accounts" in parsed) != ("provider_accounts" in raw_counts):
        raise BackupValidationError(
            "provider_accounts section and manifest.counts.provider_accounts must be present together",
        )
    if ("provider_activations" in parsed) != ("provider_activations" in raw_counts):
        raise BackupValidationError(
            "provider_activations section and manifest.counts.provider_activations must be present together",
        )
    raw_accounts_list = parsed["accounts"]
    raw_provider_accounts = parsed.get("provider_accounts", [])
    raw_provider_activations = parsed.get("provider_activations", [])
    raw_settings = parsed["settings"]
    if not isinstance(raw_accounts_list, list):
        raise BackupValidationError("accounts: expected a list")
    if len(raw_accounts_list) > max_accounts:
        raise BackupValidationError(f"accounts exceed the {max_accounts} row bound")
    if not isinstance(raw_provider_accounts, list):
        raise BackupValidationError("provider_accounts: expected a list")
    if len(raw_provider_accounts) > max_provider_accounts:
        raise BackupValidationError(f"provider_accounts exceed the {max_provider_accounts} row bound")
    if not isinstance(raw_provider_activations, list):
        raise BackupValidationError("provider_activations: expected a list")
    if len(raw_provider_activations) > max_provider_activations:
        raise BackupValidationError(f"provider_activations exceed the {max_provider_activations} row bound")
    if isinstance(raw_counts["accounts"], bool) or not isinstance(raw_counts["accounts"], int):
        raise BackupValidationError("manifest.counts.accounts: expected an integer")
    if isinstance(raw_counts["settings"], bool) or not isinstance(raw_counts["settings"], int):
        raise BackupValidationError("manifest.counts.settings: expected an integer")
    if raw_counts["accounts"] != len(raw_accounts_list):
        raise BackupValidationError("manifest.counts.accounts does not match the accounts list length")
    settings_present = raw_settings is not None
    if raw_counts["settings"] != (1 if settings_present else 0):
        raise BackupValidationError("manifest.counts.settings does not match the settings value")
    if "provider_accounts" in raw_counts:
        raw_provider_count = raw_counts["provider_accounts"]
        if isinstance(raw_provider_count, bool) or not isinstance(raw_provider_count, int):
            raise BackupValidationError("manifest.counts.provider_accounts: expected an integer")
        if raw_provider_count != len(raw_provider_accounts):
            raise BackupValidationError(
                "manifest.counts.provider_accounts does not match the provider_accounts list length",
            )
    if "provider_activations" in raw_counts:
        raw_activation_count = raw_counts["provider_activations"]
        if isinstance(raw_activation_count, bool) or not isinstance(raw_activation_count, int):
            raise BackupValidationError("manifest.counts.provider_activations: expected an integer")
        if raw_activation_count != len(raw_provider_activations):
            raise BackupValidationError(
                "manifest.counts.provider_activations does not match the provider_activations list length",
            )
    if raw_settings is not None and not isinstance(raw_settings, dict):
        raise BackupValidationError("settings: expected an object or null")

    fingerprint = raw_manifest["encryption_key_fingerprint"]
    if fingerprint is not None and (not isinstance(fingerprint, str) or not fingerprint.startswith("sha256:")):
        raise BackupValidationError("manifest.encryption_key_fingerprint: expected 'sha256:<hex>' or null")

    seen_ids: set[str] = set()
    decoded_accounts: list[dict[str, Any]] = []
    for index, raw_account in enumerate(raw_accounts_list):
        decoded = _decode_row(
            raw_account,
            _account_attr_map(),
            required=_required_account_fields(),
            path=f"accounts[{index}]",
            allowed=_ACCOUNT_BACKUP_COLUMNS,
        )
        account_id = cast("str", decoded["id"])
        if account_id in seen_ids:
            raise BackupValidationError(f"accounts[{index}]: duplicate account id in payload")
        seen_ids.add(account_id)
        decoded_accounts.append(decoded)

    seen_provider_identities: set[tuple[str, str]] = set()
    decoded_provider_accounts: list[dict[str, Any]] = []
    for index, raw_provider_account in enumerate(raw_provider_accounts):
        decoded = _decode_provider_account_row(raw_provider_account, index)
        identity = (cast("str", decoded["provider_key"]), cast("str", decoded["account_key"]))
        if identity in seen_provider_identities:
            raise BackupValidationError(f"provider_accounts[{index}]: duplicate provider account identity in payload")
        seen_provider_identities.add(identity)
        decoded_provider_accounts.append(decoded)

    seen_activation_identities: set[tuple[str, str, str]] = set()
    decoded_provider_activations: list[dict[str, Any]] = []
    for index, raw_provider_activation in enumerate(raw_provider_activations):
        decoded = _decode_provider_activation_row(raw_provider_activation, index)
        identity = (
            cast("str", decoded["provider_key"]),
            cast("str", decoded["account_key"]),
            cast("str", decoded["program"]),
        )
        if identity in seen_activation_identities:
            raise BackupValidationError(
                f"provider_activations[{index}]: duplicate activation identity in payload",
            )
        seen_activation_identities.add(identity)
        decoded_provider_activations.append(decoded)

    decoded_settings = (
        _decode_row(
            raw_settings,
            _settings_attr_map(),
            required=set(_settings_backup_columns()),
            path="settings",
            allowed=_settings_backup_columns(),
        )
        if raw_settings is not None
        else None
    )

    return BackupDocument(
        manifest=BackupManifest(
            created_at=created_at,
            account_count=len(decoded_accounts),
            settings_present=settings_present,
            encryption_key_fingerprint=fingerprint,
            provider_account_count=len(decoded_provider_accounts),
            provider_activation_count=len(decoded_provider_activations),
        ),
        accounts=decoded_accounts,
        settings=decoded_settings,
        provider_accounts=decoded_provider_accounts,
        provider_activations=decoded_provider_activations,
    )


def _required_account_fields() -> set[str]:
    return _required_row_fields(_account_attr_map(), _ACCOUNT_BACKUP_COLUMNS)


def _required_provider_account_fields() -> set[str]:
    return _required_row_fields(_provider_account_attr_map(), _PROVIDER_ACCOUNT_BACKUP_COLUMNS)


def _required_provider_activation_fields() -> set[str]:
    return _required_row_fields(_provider_activation_attr_map(), _PROVIDER_ACTIVATION_BACKUP_COLUMNS)
