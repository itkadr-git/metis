"""Cache sample invariants, independent of the retained usage totals."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.db.models import RequestLog, RequestReportHourlyRollup
from app.db.session import SessionLocal
from app.modules.accounts.usage_time_rollup import epoch_seconds, to_dimension
from app.modules.reports.schemas import ReportSummary
from tests.integration.test_report_rollup import BASE, END, _fold, _snapshot
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = pytest.mark.integration
_SOURCE = {"model_source_kind": "grok_subscription", "model_source_id": "src", "source": "model_source"}
_DAY = BASE.date().isoformat()


def _log(name: str, size: int | None, cached: int | None, **overrides: Any) -> RequestLog:
    fields: dict[str, Any] = {
        "request_id": name,
        "requested_at": BASE + timedelta(hours=2),
        "api_key_id": "report-key",
        "model": "model",
        "input_tokens": size,
        "cached_input_tokens": cached,
        "status": "success",
    }
    return RequestLog(**(fields | overrides))


async def test_filtered_cache_coverage_counts_successes_and_survives_pruning(
    async_client: AsyncClient, db_setup
) -> None:
    async with SessionLocal() as session:
        session.add_all(
            [
                _log("measured", 1000, 800, requested_at=BASE),
                _log("miss", 4000, 0),
                _log("missing", 20000, None),
                _log("no-input", None, 100),
                _log("negative", 10, -1),
                _log("invalid", 10, 11),
                _log("error", 10, 10, status="error"),
                _log("cancel", 10, 10, status="cancelled"),
                _log("internal", 10, 10, source="limit_warmup"),
                _log("probe", 10, 10, request_kind="warmup"),
                _log("other-key", 10, 10, api_key_id="other"),
                _log("other-model", 10, 10, model="other"),
            ]
        )
        await session.commit()
    params = {"start_date": _DAY, "end_date": _DAY, "timezone": "UTC", "model": "model", "api_key_id": "report-key"}
    for target in (None, BASE + timedelta(hours=1), END):
        if target is not None:
            await _fold(target)
            async with SessionLocal() as session:
                await session.execute(delete(RequestLog).where(RequestLog.requested_at < target))
                await session.commit()
        await prepare_read_snapshot("/api/reports", params=params)
        response = await async_client.get("/api/reports", params=params)
        assert response.status_code == 200
        summary = response.json()["summary"]
        assert (summary["totalRequests"], summary["totalErrors"], summary["totalCancelled"]) == (8, 1, 1)
        assert (summary["cacheUsageKnownRequests"], summary["cacheEligibleRequests"]) == (2, 6)
        assert (summary["cacheSampleCachedTokens"], summary["cacheSampleInputTokens"]) == (800, 5000)
        assert summary["cacheHitRatio"] == 0.16


@pytest.mark.parametrize(
    ("size", "cached", "known", "ratio"),
    [(100, None, 0, None), (100, 0, 1, 0), (0, 0, 1, None), (100, 100, 1, 1), (100000, 1, 1, 0.00001)],
)
async def test_weighted_cache_ratio_separates_zero_and_unknown(db_setup, size, cached, known, ratio) -> None:
    async with SessionLocal() as session:
        session.add(_log("sample", size, cached))
        await session.commit()
    report, _ = await _snapshot()
    summary = report["summary"]
    assert summary["cache_usage_known_requests"] == known
    assert summary["cache_eligible_requests"] == 1
    assert summary["cache_hit_ratio"] == ratio
    empty, _ = await _snapshot(model="absent")
    assert empty["summary"]["cache_eligible_requests"] == 0
    assert empty["summary"]["cache_hit_ratio"] is None
    old_snapshot = ReportSummary.model_validate({k: v for k, v in summary.items() if not k.startswith("cache_")})
    assert old_snapshot.cache_hit_ratio is None and old_snapshot.cache_eligible_requests is None


async def test_unknown_large_prefixes_do_not_lower_thread_cache_share(async_client: AsyncClient, db_setup) -> None:
    async with SessionLocal() as session:
        session.add_all(
            [
                _log("hit", 10000, 8000),
                _log("miss", 10000, 0),
                _log("unknown", 60000, None),
                _log("ambiguous", 10000, 0, **_SOURCE),
                _log("at-floor", 5000, 5000),
            ]
        )
        await session.commit()
    path = "/api/reports/thread-identity"
    params = {"start_date": _DAY, "end_date": _DAY, "timezone": "UTC"}
    await prepare_read_snapshot(path, params=params)
    response = await async_client.get(path, params=params)
    assert response.status_code == 200
    facet = response.json()["unkeyed"]
    assert facet["requests"] == 5
    assert (facet["cacheSampleInputTokens"], facet["cacheHitRatio"]) == (20000, 0.4)


async def test_old_buckets_and_unmarked_source_rows_never_invent_misses(db_setup) -> None:
    await _fold(BASE + timedelta(hours=1))
    async with SessionLocal() as session:
        session.add(
            RequestReportHourlyRollup(
                bucket_epoch=epoch_seconds(BASE),
                account_id=to_dimension(None),
                api_key_id="report-key",
                model="model",
                useragent_group=to_dimension(None),
                conversation_id=to_dimension(None),
                first_requested_at=BASE,
                request_count=3,
                input_tokens=3000,
                cached_input_tokens=2000,
            )
        )
        session.add_all(
            [
                _log("old-zero", 100, 0, **_SOURCE),
                _log("old-clamped", 100, 100, **_SOURCE),
                _log("old-positive", 100, 40, **_SOURCE),
                _log("legacy-source", 100, 0, model_source_id="other"),
            ]
        )
        await session.commit()
    for target in (None, END):
        if target is not None:
            await _fold(target)
        report, _ = await _snapshot()
        summary = report["summary"]
        assert (summary["total_input_tokens"], summary["total_cached_tokens"]) == (3400, 2140)
        assert (summary["cache_usage_known_requests"], summary["cache_eligible_requests"]) == (1, 7)
        assert summary["cache_hit_ratio"] == 0.4
