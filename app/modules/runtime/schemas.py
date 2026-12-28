from __future__ import annotations

from datetime import datetime

from app.modules.shared.schemas import DashboardModel

METIS_REPOSITORY = "itkadr-git/metis"


class RuntimeVersionResponse(DashboardModel):
    current_version: str
    latest_version: str | None = None
    update_available: bool = False
    checked_at: datetime
    source: str | None = None
    release_url: str = f"https://github.com/{METIS_REPOSITORY}/releases/latest"
