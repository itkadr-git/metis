from __future__ import annotations

from sqlalchemy import ColumnElement, and_, or_

from app.core.usage.logs import SUCCESS_STATUS
from app.db.models import RequestLog

_INTERNAL_LIMIT_WARMUP_SOURCE = "limit_warmup"
_INTERNAL_WARMUP_REQUEST_KINDS = ("warmup", "limit_warmup")
MISSING_USERAGENT_GROUP = "Missing User-Agent"


def _useragent_group_filter_clause(useragent_group: str | None):
    if not useragent_group:
        return None
    if useragent_group == MISSING_USERAGENT_GROUP:
        return RequestLog.useragent_group.is_(None)
    return RequestLog.useragent_group == useragent_group


def _measured_cache_clause() -> ColumnElement[bool]:
    cached = RequestLog.cached_input_tokens
    size = RequestLog.input_tokens
    # Older source adapters defaulted omissions to zero and capped counts at input.
    # Native rows already distinguished a missing counter from these endpoints.
    native = and_(
        RequestLog.model_source_id.is_(None),
        RequestLog.model_source_kind.is_(None),
        or_(RequestLog.source.is_(None), RequestLog.source != "model_source"),
    )
    return and_(
        RequestLog.status == SUCCESS_STATUS,
        cached >= 0,
        cached <= size,
        or_(
            RequestLog.cache_reported.is_(True),
            and_(RequestLog.cache_reported.is_(None), or_(native, and_(cached > 0, cached < size))),
        ),
    )


def _normal_traffic_clause():
    return and_(
        or_(RequestLog.source.is_(None), RequestLog.source != _INTERNAL_LIMIT_WARMUP_SOURCE),
        or_(
            RequestLog.request_kind.is_(None),
            RequestLog.request_kind.not_in(_INTERNAL_WARMUP_REQUEST_KINDS),
        ),
    )
