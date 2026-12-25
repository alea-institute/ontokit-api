"""Route-level tests for ontokit/api/routes/translation.py.

Handlers are called directly with a mocked AsyncSession; services the routes
delegate to (coverage, backfill, review, queue) are patched at the route module.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from ontokit.api.routes import translation as routes
from ontokit.core.auth import CurrentUser
from ontokit.core.config import settings
from ontokit.models.llm_config import ProjectLLMConfig
from ontokit.models.project import Project, ProjectMember
from ontokit.models.translation import (
    NativeReviewerLanguage,
    ProjectTranslationConfig,
    TranslationJob,
    TranslationRecord,
)
from ontokit.schemas.translation import (
    ReviewerLanguagesUpdate,
    TranslationBackfillRequest,
    TranslationBulkConfirmRequest,
    TranslationReviewRequest,
)
from ontokit.services.language_palette import LANGUAGE_PALETTE
from ontokit.services.translation_review import TranslationReviewConflict

PROJECT_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")
MEMBER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
RECORD_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
M = "ontokit.api.routes.translation"


def _result(
    value: object = None, *, scalars: list[object] | None = None, rows: list[Any] | None = None
) -> Mock:
    result = Mock()
    result.scalar_one_or_none.return_value = value
    result.scalars.return_value.all.return_value = scalars or []
    result.all.return_value = rows or []
    return result


def _project(*, is_public: bool = False, is_demo: bool = False) -> Project:
    return Project(id=PROJECT_ID, name="P", owner_id="owner", is_public=is_public, is_demo=is_demo)


def _member(role: str = "editor", user_id: str = "u1", member_id: uuid.UUID = MEMBER_ID) -> Any:
    return ProjectMember(id=member_id, project_id=PROJECT_ID, user_id=user_id, role=role)


def _config(**overrides: Any) -> ProjectTranslationConfig:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "project_id": PROJECT_ID,
        "language_tags": ["fr"],
        "verification_mechanism": "consensus",
        "consensus_threshold": 0.85,
        "confidence_threshold": 0.8,
        "translate_definitions": False,
        "translate_examples": False,
        "speed_mode": "batch",
        "provisional_gate": False,
        "primary_provider": None,
        "primary_model": "gpt-x",
        "verifier_provider": None,
        "verifier_model": None,
    }
    values.update(overrides)
    return ProjectTranslationConfig(**values)


def _record() -> TranslationRecord:
    return TranslationRecord(
        id=RECORD_ID,
        project_id=PROJECT_ID,
        entity_iri="http://example.org/Cat",
        predicate="http://www.w3.org/2004/02/skos/core#prefLabel",
        language="fr",
        proposed_value="Chat",
        state="provisional",
        confirming_member_id=None,
    )


# --- small helpers ---------------------------------------------------------------------


def test_get_git_returns_shared_service() -> None:
    sentinel = object()
    with patch(f"{M}.get_git_service", return_value=sentinel):
        assert routes._get_git() is sentinel


def test_get_redis_returns_app_pool() -> None:
    import ontokit.main as main

    with patch.object(main, "redis_pool", "pool", create=True):
        assert routes._get_redis() == "pool"


def test_get_redis_missing_attribute_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    import ontokit.main as main

    monkeypatch.delattr(main, "redis_pool", raising=False)
    assert routes._get_redis() is None


def test_record_summary_copies_public_fields() -> None:
    summary = routes._record_summary(_record())

    assert summary.id == RECORD_ID
    assert summary.proposed_value == "Chat"
    assert summary.state == "provisional"
    assert summary.confirming_member_id is None


@pytest.mark.asyncio
async def test_reviewer_languages_returns_set(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(scalars=["fr", "es", "fr"])

    assert await routes._reviewer_languages(mock_db_session, MEMBER_ID) == {"fr", "es"}


# --- membership guards -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_require_member_superadmin_without_membership_acts_as_admin(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.execute.side_effect = [_result(None), _result(_project())]

    assert await routes._require_member(mock_db_session, PROJECT_ID, "root", True) == "admin"


@pytest.mark.asyncio
async def test_require_member_superadmin_cannot_see_hidden_demo(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.execute.side_effect = [_result(None), _result(_project(is_demo=True))]

    with pytest.raises(HTTPException) as exc:
        await routes._require_member(mock_db_session, PROJECT_ID, "root", True)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_require_member_outsider_is_forbidden(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)

    with pytest.raises(HTTPException) as exc:
        await routes._require_member(mock_db_session, PROJECT_ID, "stranger", False)
    assert exc.value.status_code == 403
    assert mock_db_session.execute.await_count == 1


@pytest.mark.asyncio
async def test_owner_or_admin_rejects_editor(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(_member("editor"))

    with pytest.raises(HTTPException) as exc:
        await routes._require_owner_or_admin(mock_db_session, PROJECT_ID, "u1", False)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_owner_or_admin_allows_superadmin_with_editor_role(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.execute.return_value = _result(_member("editor"))

    await routes._require_owner_or_admin(mock_db_session, PROJECT_ID, "u1", True)


# --- project view guard ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_project_view_missing_project_is_404(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)

    with pytest.raises(HTTPException) as exc:
        await routes._require_project_view(mock_db_session, PROJECT_ID, None)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_project_view_hidden_demo_is_404(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(_project(is_demo=True))

    with pytest.raises(HTTPException) as exc:
        await routes._require_project_view(mock_db_session, PROJECT_ID, CurrentUser(id="u1"))
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_project_view_public_allows_anonymous(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(_project(is_public=True))

    await routes._require_project_view(mock_db_session, PROJECT_ID, None)
    assert mock_db_session.execute.await_count == 1


@pytest.mark.asyncio
async def test_project_view_private_requires_member_or_superadmin(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.execute.side_effect = [_result(_project()), _result(_member())]
    await routes._require_project_view(mock_db_session, PROJECT_ID, CurrentUser(id="u1"))

    mock_db_session.execute.side_effect = [_result(_project()), _result(None)]
    await routes._require_project_view(
        mock_db_session, PROJECT_ID, SimpleNamespace(id="root", is_superadmin=True)
    )

    mock_db_session.execute.side_effect = [_result(_project()), _result(None)]
    with pytest.raises(HTTPException) as exc:
        await routes._require_project_view(mock_db_session, PROJECT_ID, CurrentUser(id="x"))
    assert exc.value.status_code == 403


# --- read routes delegating to TranslationCoverageService ------------------------------


@pytest.mark.asyncio
async def test_coverage_entity_state_and_provisional_delegate_after_view_check(
    mock_db_session: AsyncMock,
) -> None:
    service = Mock()
    service.coverage = AsyncMock(return_value={"languages": ["fr"]})
    service.entity_state = AsyncMock(return_value={"state": "verified"})
    service.provisional = AsyncMock(return_value=[{"id": "r1"}])
    git = Mock()
    view = AsyncMock()
    with (
        patch(f"{M}._require_project_view", view),
        patch(f"{M}.TranslationCoverageService", return_value=service) as ctor,
    ):
        coverage = await routes.get_translation_coverage(
            PROJECT_ID, "main", mock_db_session, None, git
        )
        state = await routes.get_translation_entity_state(
            PROJECT_ID, "http://example.org/Cat", "main", mock_db_session, None, git
        )
        queue = await routes.get_provisional_translations(
            PROJECT_ID, "main", mock_db_session, None, git, "fr"
        )

    assert coverage == {"languages": ["fr"]}
    assert state == {"state": "verified"}
    assert queue == [{"id": "r1"}]
    assert view.await_count == 3
    ctor.assert_called_with(mock_db_session, git)
    service.coverage.assert_awaited_once_with(PROJECT_ID, "main")
    service.entity_state.assert_awaited_once_with(PROJECT_ID, "http://example.org/Cat", "main")
    service.provisional.assert_awaited_once_with(PROJECT_ID, "fr", "main")


@pytest.mark.asyncio
async def test_coverage_denied_for_anonymous_on_private_project(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.execute.return_value = _result(_project())
    with (
        patch(f"{M}.TranslationCoverageService") as ctor,
        pytest.raises(HTTPException) as exc,
    ):
        await routes.get_translation_coverage(PROJECT_ID, "main", mock_db_session, None, Mock())
    assert exc.value.status_code == 403
    ctor.assert_not_called()


# --- backfill preview -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "llm"),
    [
        pytest.param(None, ProjectLLMConfig(provider="openai"), id="no-translation-config"),
        pytest.param(_config(), None, id="no-llm-config"),
        pytest.param(_config(primary_model=None), ProjectLLMConfig(provider="openai"), id="model"),
    ],
)
async def test_backfill_preview_incomplete_config_is_conflict(
    mock_db_session: AsyncMock, config: Any, llm: Any
) -> None:
    mock_db_session.scalar = AsyncMock(return_value=llm)
    with (
        patch(f"{M}._require_member", AsyncMock(return_value="editor")),
        patch(f"{M}._get_config", AsyncMock(return_value=config)),
        patch(f"{M}.select_backfill_literals", AsyncMock()) as select_literals,
        pytest.raises(HTTPException) as exc,
    ):
        await routes.preview_translation_backfill(
            PROJECT_ID, "main", mock_db_session, CurrentUser(id="u1"), Mock()
        )
    assert exc.value.status_code == 409
    select_literals.assert_not_awaited()


@pytest.mark.asyncio
async def test_backfill_preview_falls_back_to_llm_provider_and_primary_verifier(
    mock_db_session: AsyncMock,
) -> None:
    mock_db_session.scalar = AsyncMock(return_value=ProjectLLMConfig(provider="anthropic"))
    literals = [object(), object()]
    cost = SimpleNamespace(
        literal_count=2,
        expected_cost_usd=0.01,
        upper_bound_cost_usd=0.05,
        batch_discount_applied=True,
    )
    era = datetime(2026, 1, 1, tzinfo=UTC)
    git = Mock()
    with (
        patch(f"{M}._require_member", AsyncMock(return_value="viewer")),
        patch(f"{M}._get_config", AsyncMock(return_value=_config(speed_mode="batch"))),
        patch(f"{M}.select_backfill_literals", AsyncMock(return_value=literals)) as select_lits,
        patch(f"{M}.preview_backfill_cost", AsyncMock(return_value=cost)) as preview,
    ):
        response = await routes.preview_translation_backfill(
            PROJECT_ID,
            "main",
            mock_db_session,
            CurrentUser(id="u1"),
            git,
            language="fr",
            era_before=era,
            never_confirmed=True,
        )

    assert response.model_dump() == {
        "literal_count": 2,
        "expected_cost_usd": 0.01,
        "upper_bound_cost_usd": 0.05,
        "batch_discount_applied": True,
    }
    select_lits.assert_awaited_once_with(
        mock_db_session,
        git,
        PROJECT_ID,
        "main",
        language="fr",
        era_before=era,
        never_confirmed=True,
    )
    preview.assert_awaited_once_with(
        literals,
        mechanism="consensus",
        primary_model="gpt-x",
        verifier_model="gpt-x",
        primary_provider="anthropic",
        speed_mode="batch",
    )
    mock_db_session.commit.assert_not_awaited()


# --- backfill launch --------------------------------------------------------------------


def _launch_request() -> TranslationBackfillRequest:
    return TranslationBackfillRequest(branch="main", language="fr", never_confirmed=True)


@pytest.mark.asyncio
async def test_backfill_launch_enqueues_with_job_id(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)
    pool = AsyncMock()
    pool.enqueue_job.return_value = Mock()
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(f"{M}.get_arq_pool", AsyncMock(return_value=pool)),
    ):
        accepted = await routes.launch_translation_backfill(
            PROJECT_ID, _launch_request(), mock_db_session, CurrentUser(id="admin")
        )

    job = mock_db_session.add.call_args.args[0]
    assert isinstance(job, TranslationJob)
    assert (job.branch, job.language, job.never_confirmed, job.status) == (
        "main",
        "fr",
        True,
        "pending",
    )
    assert accepted.job_id == str(job.id)
    pool.enqueue_job.assert_awaited_once_with(
        "run_translation_backfill_task", str(PROJECT_ID), "main", str(job.id), "admin"
    )


@pytest.mark.asyncio
async def test_backfill_launch_unique_race_is_conflict(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)
    mock_db_session.commit.side_effect = IntegrityError("insert", {}, Exception("dup"))
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(f"{M}.get_arq_pool", AsyncMock()) as get_pool,
        pytest.raises(HTTPException) as exc,
    ):
        await routes.launch_translation_backfill(
            PROJECT_ID, _launch_request(), mock_db_session, CurrentUser(id="admin")
        )
    assert exc.value.status_code == 409
    mock_db_session.rollback.assert_awaited_once()
    get_pool.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pool_factory",
    [
        pytest.param(lambda: None, id="no-pool"),
        pytest.param(lambda: AsyncMock(enqueue_job=AsyncMock(return_value=None)), id="refused"),
        pytest.param(
            lambda: AsyncMock(enqueue_job=AsyncMock(side_effect=ConnectionError("redis down"))),
            id="redis-error",
        ),
    ],
)
async def test_backfill_launch_queue_failure_removes_job_and_returns_503(
    mock_db_session: AsyncMock, pool_factory: Any
) -> None:
    mock_db_session.execute.return_value = _result(None)
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(f"{M}.get_arq_pool", AsyncMock(return_value=pool_factory())),
        pytest.raises(HTTPException) as exc,
    ):
        await routes.launch_translation_backfill(
            PROJECT_ID, _launch_request(), mock_db_session, CurrentUser(id="admin")
        )

    assert exc.value.status_code == 503
    assert exc.value.detail == "Background job queue unavailable"
    # stale-job sweep, active-job lookup, then the compensating DELETE of the claimed row
    assert mock_db_session.execute.await_count == 3
    delete_stmt = str(mock_db_session.execute.await_args_list[2].args[0])
    assert delete_stmt.startswith("DELETE FROM translation_jobs")
    assert mock_db_session.commit.await_count == 2


# --- backfill status --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backfill_status_none_when_no_job(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)
    with patch(f"{M}._require_member", AsyncMock(return_value="viewer")):
        assert (
            await routes.get_translation_backfill_status(
                PROJECT_ID, "main", mock_db_session, CurrentUser(id="u1")
            )
            is None
        )


@pytest.mark.asyncio
async def test_backfill_status_reports_latest_job(mock_db_session: AsyncMock) -> None:
    job = TranslationJob(
        id=uuid.uuid4(),
        project_id=PROJECT_ID,
        branch="main",
        status="failed",
        total_literals=10,
        completed_literals=4,
        error_message="provider timeout",
    )
    mock_db_session.execute.return_value = _result(job)
    with patch(f"{M}._require_member", AsyncMock(return_value="viewer")):
        status = await routes.get_translation_backfill_status(
            PROJECT_ID, "main", mock_db_session, CurrentUser(id="u1")
        )

    assert status is not None
    assert status.model_dump() == {
        "job_id": str(job.id),
        "status": "failed",
        "total": 10,
        "completed": 4,
        "error": "provider timeout",
    }


# --- on-demand field translation (paths not covered by test_translation_jobs) ----------


@pytest.mark.asyncio
async def test_translate_field_without_rate_limiter_is_503(mock_db_session: AsyncMock) -> None:
    from ontokit.schemas.translation import TranslateFieldRequest

    request = TranslateFieldRequest(
        entity_iri="http://example.org/Cat", predicate="skos:example", branch="main"
    )
    with (
        patch(f"{M}._require_member", AsyncMock(return_value="editor")),
        patch(f"{M}._get_redis", return_value=None),
        patch(f"{M}._get_config", AsyncMock()) as get_config,
        pytest.raises(HTTPException) as exc,
    ):
        await routes.translate_entity_field(
            PROJECT_ID, request, mock_db_session, CurrentUser(id="u1")
        )
    assert exc.value.status_code == 503
    get_config.assert_not_awaited()


@pytest.mark.asyncio
async def test_translate_field_unconfigured_project_is_conflict(
    mock_db_session: AsyncMock,
) -> None:
    from ontokit.schemas.translation import TranslateFieldRequest

    request = TranslateFieldRequest(
        entity_iri="http://example.org/Cat", predicate="skos:example", branch="main"
    )
    with (
        patch(f"{M}._require_member", AsyncMock(return_value="owner")),
        patch(f"{M}._get_redis", return_value=AsyncMock()),
        patch(f"{M}._get_config", AsyncMock(return_value=None)),
        patch(f"{M}.get_arq_pool", AsyncMock()) as get_pool,
        pytest.raises(HTTPException) as exc,
    ):
        await routes.translate_entity_field(
            PROJECT_ID, request, mock_db_session, CurrentUser(id="u1")
        )
    assert exc.value.status_code == 409
    get_pool.assert_not_awaited()


# --- reviewer management ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_reviewers_groups_languages_and_drops_members_without_any(
    mock_db_session: AsyncMock,
) -> None:
    other_id = uuid.uuid4()
    alice = _member("editor", "alice")
    bob = _member("viewer", "bob", other_id)
    mock_db_session.execute.return_value = _result(rows=[(alice, "es"), (alice, "fr"), (bob, None)])
    with patch(f"{M}._require_owner_or_admin", AsyncMock()):
        entries = await routes.list_translation_reviewers(
            PROJECT_ID, mock_db_session, CurrentUser(id="admin")
        )

    assert [e.model_dump() for e in entries] == [
        {"member_id": MEMBER_ID, "user_id": "alice", "languages": ["es", "fr"]}
    ]


@pytest.mark.asyncio
async def test_update_reviewer_replaces_languages(mock_db_session: AsyncMock) -> None:
    member = _member("editor", "alice")
    mock_db_session.execute.side_effect = [_result(member), _result(None)]
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(f"{M}.load_visible_project", AsyncMock(return_value=_project())),
    ):
        entry = await routes.update_translation_reviewer(
            PROJECT_ID,
            MEMBER_ID,
            ReviewerLanguagesUpdate(languages=["fr", "es"]),
            mock_db_session,
            CurrentUser(id="admin"),
        )

    assert entry.languages == ["fr", "es"]
    delete_stmt = str(mock_db_session.execute.await_args_list[1].args[0])
    assert delete_stmt.startswith("DELETE FROM native_reviewer_languages")
    added = [c.args[0] for c in mock_db_session.add.call_args_list]
    assert all(isinstance(row, NativeReviewerLanguage) for row in added)
    assert sorted(row.language for row in added) == ["es", "fr"]
    mock_db_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_reviewer_unknown_member_is_404(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(f"{M}.load_visible_project", AsyncMock(return_value=_project())),
        pytest.raises(HTTPException) as exc,
    ):
        await routes.update_translation_reviewer(
            PROJECT_ID,
            MEMBER_ID,
            ReviewerLanguagesUpdate(languages=["fr"]),
            mock_db_session,
            CurrentUser(id="admin"),
        )
    assert exc.value.status_code == 404
    mock_db_session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_reviewer_on_demo_project_is_forbidden(mock_db_session: AsyncMock) -> None:
    with (
        patch(f"{M}._require_owner_or_admin", AsyncMock()),
        patch(
            f"{M}.load_visible_project",
            AsyncMock(return_value=_project(is_demo=True, is_public=True)),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await routes.update_translation_reviewer(
            PROJECT_ID,
            MEMBER_ID,
            ReviewerLanguagesUpdate(languages=["fr"]),
            mock_db_session,
            CurrentUser(id="admin"),
        )
    assert exc.value.status_code == 403
    mock_db_session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_my_reviewer_languages_sorted_for_member(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.side_effect = [_result(_member()), _result(scalars=["fr", "de"])]
    with patch(f"{M}.load_visible_project", AsyncMock(return_value=_project())):
        response = await routes.get_my_reviewer_languages(
            PROJECT_ID, mock_db_session, CurrentUser(id="u1")
        )
    assert response.languages == ["de", "fr"]


@pytest.mark.asyncio
async def test_my_reviewer_languages_superadmin_and_outsider(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.return_value = _result(None)
    with (
        patch(f"{M}.load_visible_project", AsyncMock(return_value=_project())),
        patch.object(settings, "superadmin_user_ids", "root"),
    ):
        response = await routes.get_my_reviewer_languages(
            PROJECT_ID, mock_db_session, CurrentUser(id="root")
        )
        assert response.languages == []
        with pytest.raises(HTTPException) as exc:
            await routes.get_my_reviewer_languages(
                PROJECT_ID, mock_db_session, CurrentUser(id="stranger")
            )
    assert exc.value.status_code == 403


# --- confirm / reject / bulk ------------------------------------------------------------


def _review_db(mock_db_session: AsyncMock, record: TranslationRecord | None) -> None:
    mock_db_session.execute.side_effect = [
        _result(_project()),  # project with github_integration
        _result(_member()),  # membership
        _result(scalars=["fr"]),  # reviewer languages
        _result(record),  # translation record
    ]


@pytest.fixture
def review_service() -> Any:
    service = Mock()
    service.confirm_loaded = AsyncMock()
    service.reject_loaded = AsyncMock()
    identity = Mock()
    identity.resolve = AsyncMock(return_value=("Reviewer", "reviewer@example.test"))
    with (
        patch(f"{M}.TranslationReviewService", return_value=service),
        patch(f"{M}.CommitIdentityService", return_value=identity),
    ):
        yield service


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [False, True])
async def test_review_record_confirm_and_reject(
    mock_db_session: AsyncMock, review_service: Any, reject: bool
) -> None:
    record = _record()
    _review_db(mock_db_session, record)
    handler = routes.reject_translation_record if reject else routes.confirm_translation_record

    summary = await handler(
        PROJECT_ID,
        RECORD_ID,
        TranslationReviewRequest(branch="main"),
        mock_db_session,
        CurrentUser(id="u1", name="Reviewer"),
        Mock(),
    )

    assert summary.id == RECORD_ID
    called = review_service.reject_loaded if reject else review_service.confirm_loaded
    skipped = review_service.confirm_loaded if reject else review_service.reject_loaded
    skipped.assert_not_awaited()
    kwargs = called.await_args.kwargs
    assert kwargs["branch"] == "main"
    assert kwargs["reviewer_languages"] == {"fr"}
    assert kwargs["record"] is record
    assert kwargs["author_name"] == "Reviewer"
    assert kwargs["author_email"] == "reviewer@example.test"
    assert kwargs["filename"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("review_service")
async def test_review_missing_project_is_404(mock_db_session: AsyncMock) -> None:
    mock_db_session.execute.side_effect = [_result(None)]
    with pytest.raises(HTTPException) as exc:
        await routes.confirm_translation_record(
            PROJECT_ID,
            RECORD_ID,
            TranslationReviewRequest(branch="main"),
            mock_db_session,
            CurrentUser(id="u1"),
            Mock(),
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_review_non_member_is_403(mock_db_session: AsyncMock, review_service: Any) -> None:
    mock_db_session.execute.side_effect = [_result(_project()), _result(None)]
    with pytest.raises(HTTPException) as exc:
        await routes.confirm_translation_record(
            PROJECT_ID,
            RECORD_ID,
            TranslationReviewRequest(branch="main"),
            mock_db_session,
            CurrentUser(id="stranger"),
            Mock(),
        )
    assert exc.value.status_code == 403
    review_service.confirm_loaded.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("review_service")
async def test_review_missing_record_is_404(mock_db_session: AsyncMock) -> None:
    _review_db(mock_db_session, None)
    with pytest.raises(HTTPException) as exc:
        await routes.reject_translation_record(
            PROJECT_ID,
            RECORD_ID,
            TranslationReviewRequest(branch="main"),
            mock_db_session,
            CurrentUser(id="u1"),
            Mock(),
        )
    assert exc.value.status_code == 404
    assert exc.value.detail == "Translation record not found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "code"),
    [
        pytest.param(PermissionError("not a native reviewer for fr"), 403, id="permission"),
        pytest.param(ValueError("record already confirmed"), 409, id="value"),
        pytest.param(TranslationReviewConflict("branch moved"), 409, id="conflict"),
    ],
)
async def test_review_service_errors_map_to_http(
    mock_db_session: AsyncMock, review_service: Any, error: Exception, code: int
) -> None:
    _review_db(mock_db_session, _record())
    review_service.confirm_loaded.side_effect = error
    with pytest.raises(HTTPException) as exc:
        await routes.confirm_translation_record(
            PROJECT_ID,
            RECORD_ID,
            TranslationReviewRequest(branch="main"),
            mock_db_session,
            CurrentUser(id="u1"),
            Mock(),
        )
    assert exc.value.status_code == code
    assert exc.value.detail == str(error)


@pytest.mark.asyncio
async def test_bulk_confirm_reports_each_record_and_rolls_back_failures(
    mock_db_session: AsyncMock,
) -> None:
    ok_id, bad_id = uuid.uuid4(), uuid.uuid4()

    async def fake_review(**kwargs: Any) -> None:
        assert kwargs["reject"] is False
        assert kwargs["data"].branch == "main"
        if kwargs["record_id"] == bad_id:
            raise HTTPException(status_code=409, detail="record already confirmed")

    with patch(f"{M}._review_record", side_effect=fake_review):
        response = await routes.confirm_translation_records_bulk(
            PROJECT_ID,
            TranslationBulkConfirmRequest(branch="main", record_ids=[ok_id, bad_id]),
            mock_db_session,
            CurrentUser(id="u1"),
            Mock(),
        )

    assert [r.model_dump() for r in response.results] == [
        {"record_id": ok_id, "ok": True, "error": None},
        {"record_id": bad_id, "ok": False, "error": "record already confirmed"},
    ]
    mock_db_session.rollback.assert_awaited_once()


# --- public palette ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_palette_handler_returns_language_palette() -> None:
    assert await routes.get_language_palette() is LANGUAGE_PALETTE


def test_palette_is_served_without_auth(client: TestClient) -> None:
    response = client.get("/api/v1/translation/palette")

    assert response.status_code == 200
    assert len(response.json()) == len(LANGUAGE_PALETTE)
