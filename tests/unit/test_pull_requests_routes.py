"""Tests for pull request route endpoints."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Generator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ontokit.api.routes.pull_requests import get_service, retry_pull_request_github_sync
from ontokit.core.auth import ANONYMOUS_USER
from ontokit.main import app
from ontokit.schemas.pull_request import (
    CommentListResponse,
    CommentResponse,
    GitHubIntegrationResponse,
    OpenPRsSummary,
    PRCommitListResponse,
    PRDiffResponse,
    PRListResponse,
    PRMergeResponse,
    PRResponse,
    PRSettingsResponse,
    ReviewListResponse,
    ReviewResponse,
)
from ontokit.services.pull_request_service import PullRequestService

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
PROJECT_UUID = UUID(PROJECT_ID)
COMMENT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
BASE = "/api/v1/projects"
NOW = datetime.now(tz=UTC)

# Reusable response fixtures
_PR_RESP = PRResponse(
    id=PROJECT_UUID,
    project_id=PROJECT_UUID,
    pr_number=1,
    title="Test",
    source_branch="feature",
    target_branch="main",
    status="open",
    author_id="test-user-id",
    created_at=NOW,
)

_MERGE_SUCCESS = PRMergeResponse(
    success=True,
    message="Merged",
    merged_at=NOW,
    merge_commit_hash="abc123",
)

_MERGE_FAILURE = PRMergeResponse(
    success=False,
    message="Cannot merge",
)

_REVIEW_RESP = ReviewResponse(
    id=PROJECT_UUID,
    pull_request_id=PROJECT_UUID,
    reviewer_id="test-user-id",
    status="approved",
    body="LGTM",
    created_at=NOW,
)

_COMMENT_RESP = CommentResponse(
    id=UUID(COMMENT_ID),
    pull_request_id=PROJECT_UUID,
    author_id="test-user-id",
    body="Nice",
    created_at=NOW,
)

_INTEGRATION_RESP = GitHubIntegrationResponse(
    id=PROJECT_UUID,
    project_id=PROJECT_UUID,
    repo_owner="owner",
    repo_name="repo",
    default_branch="main",
    sync_enabled=False,
    created_at=NOW,
)

_PR_SETTINGS_RESP = PRSettingsResponse(pr_approval_required=1)


@pytest.fixture
def svc_client(
    authed_client: tuple[TestClient, AsyncMock],
) -> Generator[tuple[TestClient, AsyncMock], None, None]:
    """Inject a mocked PullRequestService into the app."""
    client, _mock_session = authed_client
    mock_svc = AsyncMock()
    mock_svc.db = AsyncMock()
    # The push handler returns whether to enqueue a GitHub sync; default to no.
    mock_svc.handle_github_push_webhook.return_value = False
    app.dependency_overrides[get_service] = lambda: mock_svc
    yield client, mock_svc
    app.dependency_overrides.pop(get_service, None)


# ---------------------------------------------------------------------------
# Delegation endpoint tests
# ---------------------------------------------------------------------------


class TestOpenPRSummary:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_open_pr_summary.return_value = OpenPRsSummary(total_open=0, by_project=[])
        resp = client.get(f"{BASE}/pull-requests/open-summary")
        assert resp.status_code == 200
        svc.get_open_pr_summary.assert_awaited_once()


class TestListPullRequests:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.list_pull_requests.return_value = PRListResponse(items=[], total=0, skip=0, limit=20)
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests")
        assert resp.status_code == 200
        svc.list_pull_requests.assert_awaited_once()


class TestCreatePullRequest:
    def test_returns_201(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.create_pull_request.return_value = _PR_RESP
        resp = client.post(
            f"{BASE}/{PROJECT_ID}/pull-requests",
            json={
                "title": "Test PR",
                "source_branch": "feature",
                "target_branch": "main",
            },
        )
        assert resp.status_code == 201
        svc.create_pull_request.assert_awaited_once()


class TestGetPullRequest:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_pull_request.return_value = _PR_RESP
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1")
        assert resp.status_code == 200
        svc.get_pull_request.assert_awaited_once()


class TestUpdatePullRequest:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.update_pull_request.return_value = _PR_RESP
        resp = client.patch(
            f"{BASE}/{PROJECT_ID}/pull-requests/1",
            json={"title": "Updated"},
        )
        assert resp.status_code == 200
        svc.update_pull_request.assert_awaited_once()


class TestClosePullRequest:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.close_pull_request.return_value = _PR_RESP
        resp = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/close")
        assert resp.status_code == 200
        svc.close_pull_request.assert_awaited_once()


class TestReopenPullRequest:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.reopen_pull_request.return_value = _PR_RESP
        resp = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/reopen")
        assert resp.status_code == 200
        svc.reopen_pull_request.assert_awaited_once()


class TestRetryGitHubSync:
    def test_returns_200(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.retry_github_sync.return_value = _PR_RESP
        resp = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/github-sync/retry")
        assert resp.status_code == 200
        svc.retry_github_sync.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_anonymous_user_rejected_before_service_access(self) -> None:
        svc = AsyncMock()

        with pytest.raises(HTTPException) as exc_info:
            await retry_pull_request_github_sync(
                project_id=PROJECT_UUID,
                pr_number=1,
                service=svc,
                user=ANONYMOUS_USER,
            )

        assert exc_info.value.status_code == 403
        svc.retry_github_sync.assert_not_awaited()


class TestMergePullRequest:
    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_merge_success_enqueues_reindex(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        svc.get_pull_request.return_value = _PR_RESP
        svc.merge_pull_request.return_value = _MERGE_SUCCESS

        mock_pool = AsyncMock()
        mock_pool_fn.return_value = mock_pool

        resp = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/merge")
        assert resp.status_code == 200
        svc.get_pull_request.assert_awaited_once()
        svc.merge_pull_request.assert_awaited_once()
        mock_pool.enqueue_job.assert_awaited_once()

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_merge_failure_skips_reindex(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        svc.get_pull_request.return_value = _PR_RESP
        svc.merge_pull_request.return_value = _MERGE_FAILURE

        resp = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/merge")
        assert resp.status_code == 200
        mock_pool_fn.assert_not_awaited()


class TestReviews:
    def test_list_reviews(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.list_reviews.return_value = ReviewListResponse(items=[], total=0)
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1/reviews")
        assert resp.status_code == 200
        svc.list_reviews.assert_awaited_once()

    def test_create_review(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.create_review.return_value = _REVIEW_RESP
        resp = client.post(
            f"{BASE}/{PROJECT_ID}/pull-requests/1/reviews",
            json={"body": "LGTM", "status": "approved"},
        )
        assert resp.status_code == 201
        svc.create_review.assert_awaited_once()

    @pytest.mark.parametrize("body", [{}, {"status": "pending"}, {"status": ""}, {"status": None}])
    def test_invalid_review_status_never_calls_service(
        self, svc_client: tuple[TestClient, AsyncMock], body: dict[str, object]
    ) -> None:
        client, svc = svc_client
        response = client.post(f"{BASE}/{PROJECT_ID}/pull-requests/1/reviews", json=body)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "status"]
        svc.create_review.assert_not_awaited()

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize(
        ("project_id", "pr_number", "field"),
        [("not-a-uuid", "1", "project_id"), (PROJECT_ID, "not-an-integer", "pr_number")],
    )
    def test_malformed_review_identifier_never_calls_service(
        self,
        svc_client: tuple[TestClient, AsyncMock],
        method: str,
        project_id: str,
        pr_number: str,
        field: str,
    ) -> None:
        client, svc = svc_client
        kwargs = {"json": {"status": "commented"}} if method == "post" else {}
        response = client.request(
            method, f"{BASE}/{project_id}/pull-requests/{pr_number}/reviews", **kwargs
        )
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["path", field]
        svc.create_review.assert_not_awaited()
        svc.list_reviews.assert_not_awaited()

    def test_list_review_response_preserves_fields(
        self, svc_client: tuple[TestClient, AsyncMock]
    ) -> None:
        client, svc = svc_client
        svc.list_reviews.return_value = ReviewListResponse(items=[_REVIEW_RESP], total=1)
        response = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1/reviews")
        assert response.status_code == 200
        assert response.json() == {
            "items": [
                {
                    "id": PROJECT_ID,
                    "pull_request_id": PROJECT_ID,
                    "reviewer_id": "test-user-id",
                    "reviewer": None,
                    "status": "approved",
                    "body": "LGTM",
                    "github_review_id": None,
                    "created_at": NOW.isoformat().replace("+00:00", "Z"),
                }
            ],
            "total": 1,
        }
        assert svc.list_reviews.await_args.args[:2] == (PROJECT_UUID, 1)


class TestComments:
    def test_list_comments(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.list_comments.return_value = CommentListResponse(items=[], total=0)
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1/comments")
        assert resp.status_code == 200
        svc.list_comments.assert_awaited_once()

    def test_create_comment(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.create_comment.return_value = _COMMENT_RESP
        resp = client.post(
            f"{BASE}/{PROJECT_ID}/pull-requests/1/comments",
            json={"body": "Nice work"},
        )
        assert resp.status_code == 201
        svc.create_comment.assert_awaited_once()

    def test_update_comment(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.update_comment.return_value = _COMMENT_RESP
        resp = client.patch(
            f"{BASE}/{PROJECT_ID}/pull-requests/1/comments/{COMMENT_ID}",
            json={"body": "Updated comment"},
        )
        assert resp.status_code == 200
        svc.update_comment.assert_awaited_once()

    def test_delete_comment(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.delete_comment.return_value = None
        resp = client.delete(
            f"{BASE}/{PROJECT_ID}/pull-requests/1/comments/{COMMENT_ID}",
        )
        assert resp.status_code == 204
        svc.delete_comment.assert_awaited_once()


class TestCommitsAndDiff:
    def test_get_pr_commits(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_pr_commits.return_value = PRCommitListResponse(items=[], total=0)
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1/commits")
        assert resp.status_code == 200
        svc.get_pr_commits.assert_awaited_once()

    def test_get_pr_diff(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_pr_diff.return_value = PRDiffResponse(
            files=[], total_additions=0, total_deletions=0, files_changed=0
        )
        resp = client.get(f"{BASE}/{PROJECT_ID}/pull-requests/1/diff")
        assert resp.status_code == 200
        svc.get_pr_diff.assert_awaited_once()


# NOTE: Branch routes (list_branches, create_branch, switch_branch) are defined
# in both pull_requests.py and projects.py with the same URL prefix "/projects".
# Since projects.py is registered first, its routes take precedence. Those
# routes are tested in test_projects_routes.py instead.


class TestGitHubIntegration:
    def test_get_integration(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_github_integration.return_value = _INTEGRATION_RESP
        resp = client.get(f"{BASE}/{PROJECT_ID}/github-integration")
        assert resp.status_code == 200
        svc.get_github_integration.assert_awaited_once()

    def test_create_integration(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.create_github_integration.return_value = _INTEGRATION_RESP
        resp = client.post(
            f"{BASE}/{PROJECT_ID}/github-integration",
            json={
                "repo_owner": "owner",
                "repo_name": "repo",
            },
        )
        assert resp.status_code == 201
        svc.create_github_integration.assert_awaited_once()

    def test_update_integration(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.update_github_integration.return_value = _INTEGRATION_RESP
        resp = client.patch(
            f"{BASE}/{PROJECT_ID}/github-integration",
            json={"sync_enabled": True},
        )
        assert resp.status_code == 200
        svc.update_github_integration.assert_awaited_once()

    def test_get_webhook_secret(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_webhook_secret.return_value = {"webhook_secret": "s3cr3t"}
        resp = client.get(f"{BASE}/{PROJECT_ID}/github-integration/webhook-secret")
        assert resp.status_code == 200
        assert resp.json()["webhook_secret"] == "s3cr3t"

    def test_setup_webhook(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.setup_or_detect_webhook.return_value = {"status": "created", "hook_id": 42}
        resp = client.post(f"{BASE}/{PROJECT_ID}/github-integration/webhook-setup")
        assert resp.status_code == 200
        svc.setup_or_detect_webhook.assert_awaited_once()

    def test_delete_integration(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.delete_github_integration.return_value = None
        resp = client.delete(f"{BASE}/{PROJECT_ID}/github-integration")
        assert resp.status_code == 204
        svc.delete_github_integration.assert_awaited_once()


class TestPRSettings:
    def test_get_settings(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.get_pr_settings.return_value = _PR_SETTINGS_RESP
        resp = client.get(f"{BASE}/{PROJECT_ID}/pr-settings")
        assert resp.status_code == 200
        svc.get_pr_settings.assert_awaited_once()

    def test_update_settings(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        svc.update_pr_settings.return_value = _PR_SETTINGS_RESP
        resp = client.patch(
            f"{BASE}/{PROJECT_ID}/pr-settings",
            json={"pr_approval_required": 1},
        )
        assert resp.status_code == 200
        svc.update_pr_settings.assert_awaited_once()


# ---------------------------------------------------------------------------
# GitHub Webhook endpoint tests
# ---------------------------------------------------------------------------


def _sign(secret: str, body: bytes) -> str:
    """Compute the GitHub webhook signature."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _make_integration(
    *,
    webhooks_enabled: bool = True,
    webhook_secret: str | None = "test-secret",
) -> MagicMock:
    integration = MagicMock()
    integration.webhooks_enabled = webhooks_enabled
    integration.webhook_secret = webhook_secret
    return integration


class TestGitHubWebhook:
    """Tests for POST /api/v1/projects/webhooks/github/{project_id}."""

    WEBHOOK_URL = f"{BASE}/webhooks/github/{PROJECT_ID}"

    def _post_webhook(
        self,
        client: TestClient,
        payload: Any,
        event: str = "ping",
        secret: str = "test-secret",
    ) -> Any:
        body = json.dumps(payload).encode()
        sig = _sign(secret, body)
        return client.post(
            self.WEBHOOK_URL,
            content=body,
            headers={
                "x-hub-signature-256": sig,
                "x-github-event": event,
                "content-type": "application/json",
            },
        )

    def _setup_integration(self, svc: AsyncMock, integration: MagicMock | None = None) -> None:
        """Configure mock_svc.db.execute to return the given integration."""
        if integration is None:
            integration = _make_integration()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = integration
        svc.db.execute.return_value = mock_result

    @pytest.mark.asyncio
    async def test_advertised_url_reaches_this_endpoint(
        self, svc_client: tuple[TestClient, AsyncMock]
    ) -> None:
        """Owners paste this address into GitHub, so it must be the real route."""
        client, svc = svc_client
        self._setup_integration(svc)
        service = PullRequestService(AsyncMock(), git_service=MagicMock())
        owner = MagicMock(id="owner")
        with (
            patch.object(
                service, "_get_project", AsyncMock(return_value=MagicMock(owner_id="owner"))
            ),
            patch.object(
                service, "_get_github_integration", AsyncMock(return_value=_make_integration())
            ),
        ):
            url = (await service.get_webhook_secret(PROJECT_UUID, owner))["webhook_url"]
        assert url is not None
        body = b"{}"

        resp = client.post(
            url,
            content=body,
            headers={
                "x-hub-signature-256": _sign("test-secret", body),
                "x-github-event": "ping",
                "content-type": "application/json",
            },
        )

        assert resp.status_code == 200

    # --- Payload encoding ---

    def _post_raw(self, client: TestClient, body: bytes, content_type: str) -> Any:
        return client.post(
            self.WEBHOOK_URL,
            content=body,
            headers={
                "x-hub-signature-256": _sign("test-secret", body),
                "x-github-event": "pull_request",
                "content-type": content_type,
            },
        )

    def test_form_encoded_payload_is_accepted(
        self, svc_client: tuple[TestClient, AsyncMock]
    ) -> None:
        """GitHub's default content type for a webhook added by hand."""
        client, svc = svc_client
        self._setup_integration(svc)
        pull = {"number": 42, "title": "A & B = 100% \u00e9"}
        body = urlencode({"payload": json.dumps({"action": "edited", "pull_request": pull})})

        resp = self._post_raw(client, body.encode(), "application/x-www-form-urlencoded")

        assert resp.status_code == 200
        svc.handle_github_pr_webhook.assert_awaited_once_with(PROJECT_UUID, "edited", pull)

    @pytest.mark.parametrize(
        ("body", "content_type"),
        [
            (b"not json", "application/json"),
            (b"[]", "application/json"),
            (b"\xff", "application/json"),
            (b"other=1", "application/x-www-form-urlencoded"),
            (b"", "application/x-www-form-urlencoded"),
        ],
    )
    def test_undecodable_payload_returns_400(
        self, svc_client: tuple[TestClient, AsyncMock], body: bytes, content_type: str
    ) -> None:
        client, svc = svc_client
        self._setup_integration(svc)

        assert self._post_raw(client, body, content_type).status_code == 400
        svc.handle_github_pr_webhook.assert_not_awaited()

    # --- Error cases ---

    def test_no_integration_returns_404(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        svc.db.execute.return_value = mock_result
        resp = self._post_webhook(client, {})
        assert resp.status_code == 404

    def test_webhooks_disabled_returns_403(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        self._setup_integration(svc, _make_integration(webhooks_enabled=False))
        resp = self._post_webhook(client, {})
        assert resp.status_code == 403
        assert "not enabled" in resp.json()["detail"]

    def test_no_webhook_secret_returns_500(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        self._setup_integration(svc, _make_integration(webhook_secret=None))
        resp = self._post_webhook(client, {})
        assert resp.status_code == 500
        assert "not configured" in resp.json()["detail"]

    def test_invalid_signature_returns_403(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        self._setup_integration(svc)
        body = json.dumps({}).encode()
        resp = client.post(
            self.WEBHOOK_URL,
            content=body,
            headers={
                "x-hub-signature-256": "sha256=invalid",
                "x-github-event": "ping",
                "content-type": "application/json",
            },
        )
        assert resp.status_code == 403
        assert "Invalid webhook signature" in resp.json()["detail"]

    # --- Successful event handling ---

    def test_pull_request_event(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        self._setup_integration(svc)
        payload = {
            "action": "opened",
            "pull_request": {"number": 1, "title": "Test"},
        }
        resp = self._post_webhook(client, payload, event="pull_request")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        svc.handle_github_pr_webhook.assert_awaited_once_with(
            PROJECT_UUID,
            "opened",
            {"number": 1, "title": "Test"},
        )

    def test_pull_request_review_event(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        self._setup_integration(svc)
        payload = {
            "action": "submitted",
            "review": {"id": 99, "state": "approved"},
            "pull_request": {"number": 1},
        }
        resp = self._post_webhook(client, payload, event="pull_request_review")
        assert resp.status_code == 200
        svc.handle_github_review_webhook.assert_awaited_once_with(
            PROJECT_UUID,
            "submitted",
            {"id": 99, "state": "approved"},
            {"number": 1},
        )

    def test_push_event_calls_handler(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        client, svc = svc_client
        # db.execute is called twice: once for integration, once for sync config.
        integration = _make_integration()
        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = None
        svc.db.execute.side_effect = [result1, result2]

        payload = {
            "ref": "refs/heads/main",
            "commits": [{"id": "abc", "added": [], "modified": ["ontology.ttl"]}],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        svc.handle_github_push_webhook.assert_awaited_once_with(
            PROJECT_UUID,
            "refs/heads/main",
            [{"id": "abc", "added": [], "modified": ["ontology.ttl"]}],
        )

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_default_branch_push_enqueues_one_github_sync_job(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        """A push the handler accepts enqueues exactly one per-project worker sync."""
        client, svc = svc_client
        svc.handle_github_push_webhook.return_value = True
        integration = _make_integration()
        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = None  # no remote-sync config
        svc.db.execute.side_effect = [result1, result2]
        mock_pool = AsyncMock()
        mock_pool_fn.return_value = mock_pool

        resp = self._post_webhook(client, {"ref": "refs/heads/main", "commits": []}, event="push")

        assert resp.status_code == 200
        mock_pool.enqueue_job.assert_awaited_once_with(
            "sync_github_project_task",
            PROJECT_ID,
            _job_id=f"github-push-sync:{PROJECT_ID}",
        )

    @pytest.mark.parametrize(
        "ref",
        ["refs/heads/main", "refs/heads/feature", "refs/tags/v1.0"],
    )
    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_declined_push_enqueues_no_github_sync_job(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
        ref: str,
    ) -> None:
        """Non-default refs, outbound-only and sync-disabled pushes (handler says no)."""
        client, svc = svc_client
        svc.handle_github_push_webhook.return_value = False
        integration = _make_integration()
        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = None
        svc.db.execute.side_effect = [result1, result2]
        mock_pool = AsyncMock()
        mock_pool_fn.return_value = mock_pool

        resp = self._post_webhook(client, {"ref": ref, "commits": []}, event="push")

        assert resp.status_code == 200
        mock_pool.enqueue_job.assert_not_awaited()

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_github_sync_enqueue_failure_still_returns_ok(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        svc.handle_github_push_webhook.return_value = True
        self._setup_integration(svc)
        mock_pool = AsyncMock()
        mock_pool.enqueue_job.side_effect = RuntimeError("redis down")
        mock_pool_fn.return_value = mock_pool

        resp = self._post_webhook(client, {"ref": "refs/tags/v1", "commits": []}, event="push")

        assert resp.status_code == 200
        mock_pool.enqueue_job.assert_awaited_once()

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_push_event_triggers_sync_when_configured(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        integration = _make_integration()
        sync_config = MagicMock()
        sync_config.branch = "main"
        sync_config.file_path = "ontology.ttl"
        sync_config.status = "idle"

        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = sync_config
        svc.db.execute.side_effect = [result1, result2]

        mock_pool = AsyncMock()
        mock_pool_fn.return_value = mock_pool

        payload = {
            "ref": "refs/heads/main",
            "commits": [{"id": "abc", "added": [], "modified": ["ontology.ttl"]}],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        mock_pool.enqueue_job.assert_awaited_once_with("run_remote_check_task", PROJECT_ID)
        assert sync_config.status == "checking"

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_push_sync_no_pool_restores_status(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        integration = _make_integration()
        sync_config = MagicMock()
        sync_config.branch = "main"
        sync_config.file_path = "ontology.ttl"
        sync_config.status = "idle"

        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = sync_config
        svc.db.execute.side_effect = [result1, result2]

        mock_pool_fn.return_value = None

        payload = {
            "ref": "refs/heads/main",
            "commits": [{"id": "abc", "added": [], "modified": ["ontology.ttl"]}],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        assert sync_config.status == "idle"

    @patch("ontokit.api.routes.pull_requests.get_arq_pool", new_callable=AsyncMock)
    def test_push_sync_pool_error_restores_status(
        self,
        mock_pool_fn: AsyncMock,
        svc_client: tuple[TestClient, AsyncMock],
    ) -> None:
        client, svc = svc_client
        integration = _make_integration()
        sync_config = MagicMock()
        sync_config.branch = "main"
        sync_config.file_path = "ontology.ttl"
        sync_config.status = "idle"

        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = sync_config
        svc.db.execute.side_effect = [result1, result2]

        mock_pool = AsyncMock()
        mock_pool.enqueue_job.side_effect = RuntimeError("connection lost")
        mock_pool_fn.return_value = mock_pool

        payload = {
            "ref": "refs/heads/main",
            "commits": [{"id": "abc", "added": [], "modified": ["ontology.ttl"]}],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        assert sync_config.status == "idle"

    def test_push_event_non_branch_ref_skips_sync(
        self, svc_client: tuple[TestClient, AsyncMock]
    ) -> None:
        """Push events for tags (refs/tags/...) should skip sync config lookup."""
        client, svc = svc_client
        self._setup_integration(svc)
        payload = {
            "ref": "refs/tags/v1.0",
            "commits": [],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        svc.handle_github_push_webhook.assert_awaited_once()
        # db.execute called only once (for integration lookup)
        assert svc.db.execute.await_count == 1

    def test_push_event_file_not_touched_skips_sync(
        self, svc_client: tuple[TestClient, AsyncMock]
    ) -> None:
        """If the tracked file is not in the pushed commits, skip sync."""
        client, svc = svc_client
        integration = _make_integration()
        sync_config = MagicMock()
        sync_config.branch = "main"
        sync_config.file_path = "ontology.ttl"
        sync_config.status = "idle"

        result1 = MagicMock()
        result1.scalar_one_or_none.return_value = integration
        result2 = MagicMock()
        result2.scalar_one_or_none.return_value = sync_config
        svc.db.execute.side_effect = [result1, result2]

        payload = {
            "ref": "refs/heads/main",
            "commits": [{"id": "abc", "added": ["readme.md"], "modified": []}],
        }
        resp = self._post_webhook(client, payload, event="push")
        assert resp.status_code == 200
        assert sync_config.status == "idle"

    def test_unhandled_event_returns_ok(self, svc_client: tuple[TestClient, AsyncMock]) -> None:
        """Unknown event types should still return 200 ok."""
        client, svc = svc_client
        self._setup_integration(svc)
        resp = self._post_webhook(client, {"zen": "hi"}, event="ping")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
