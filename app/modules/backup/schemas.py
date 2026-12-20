"""Dashboard API schemas for the backup/restore operator surface.

The restore response carries counts and cleared-reference names only: no row
identifier, credential field or payload fragment exists on the schema, so
nothing from a backup document can ever be echoed back to the operator.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.modules.shared.schemas import DashboardModel


class BackupRestoreResponse(DashboardModel):
    """Counts-only outcome of a successful restore.

    Deliberately has no row-id or credential field: the export document is the
    only carrier of restore contents, and the dashboard answer states how many
    rows each section touched.
    """

    status: Literal["restored"] = "restored"
    accounts_created: int = Field(default=0, ge=0)
    accounts_updated: int = Field(default=0, ge=0)
    provider_accounts_created: int = Field(default=0, ge=0)
    provider_accounts_updated: int = Field(default=0, ge=0)
    settings_restored: bool = False
    cleared_settings_references: list[str] = Field(default_factory=list)
