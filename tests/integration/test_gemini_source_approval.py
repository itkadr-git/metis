from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import event, select

from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources.catalog import list_gemini_catalog_models
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from tests.integration.test_gemini_project_cache import _OTHER
from tests.integration.test_gemini_project_cache import projects as projects
from tests.integration.test_gemini_project_source import _ALIAS, _KEY
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_transport import _NAME, _PROJECT, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("change", ["revoked", "other", "offline"])
async def test_project_approval_is_rechecked_after_mapping_flush(project, session_factory, change):
    session = session_factory()
    flushed = False

    @event.listens_for(session.sync_session, "after_flush")
    def revoke(db, context):
        nonlocal flushed
        if any(isinstance(row, ModelSourceModel) for row in db.new):
            flushed = True

    async def approval(owner):
        if not flushed:
            return _PROJECT
        if change == "offline":
            raise RuntimeError("private-marker")
        return _OTHER if change == "other" else None

    pending = replace(project, session_factory=lambda: session, resolve_approved_project=approval)
    with pytest.raises(ModelSourceForwardingError) as caught:
        await pending.configure((_ALIAS,))
    assert flushed and "private-marker" not in str(caught.value)
    assert _code(caught.value) == (
        "model_source_lookup_unavailable" if change == "offline" else "gemini_api_not_approved"
    )
    async with session_factory() as db:
        assert await db.scalar(select(ModelSource)) is None
        assert await db.scalar(select(ModelSourceModel)) is None
    assert await project.configure((_ALIAS,))


@pytest.mark.parametrize("operation", ["catalog", "select", "resolve"])
async def test_project_switch_during_read_rejects_stale_access(projects, session_factory, operation):
    (first, second), (_, second_id) = projects
    scope, _ = await first.select(_KEY, _NAME, "conversation")
    session = session_factory()
    approved = _PROJECT

    @event.listens_for(session.sync_session, "after_transaction_end")
    def switch(db, transaction):
        nonlocal approved
        approved = _OTHER

    async def approval(owner):
        return approved

    pending = replace(first, session_factory=lambda: session, resolve_approved_project=approval)
    with pytest.raises(ModelSourceForwardingError) as caught:
        if operation == "catalog":
            await list_gemini_catalog_models(pending, _KEY)
        elif operation == "select":
            await pending.select(_KEY, _NAME, "conversation")
        else:
            await pending.resolve(scope)
    assert approved == _OTHER and _code(caught.value) == "gemini_api_not_approved"
    assert await second.resolve(scope) is None
    assert [entry.slug for entry in await list_gemini_catalog_models(second, _KEY)] == [_NAME]
    assert (await second.select(_KEY, _NAME, "conversation"))[0].source_id == second_id
