"""Lint configuration rule lists carry upper bounds and fit their column."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ontokit.core.limits import MAX_LINT_ENABLED_RULES, MAX_LINT_RULE_ID_LENGTH
from ontokit.models.lint_config import ProjectLintConfig
from ontokit.schemas.lint import LintConfigUpdate
from ontokit.services.linter import ALL_RULE_IDS

PROJECT_ID = "12345678-1234-5678-1234-567812345678"
URL = f"/api/v1/projects/{PROJECT_ID}/lint/config"
RULE = sorted(ALL_RULE_IDS)[0]


def _column_length() -> int:
    length = ProjectLintConfig.__table__.c.enabled_rules.type.length
    assert isinstance(length, int)
    return length


def test_registry_fits_within_limits() -> None:
    assert len(ALL_RULE_IDS) <= MAX_LINT_ENABLED_RULES
    assert max(map(len, ALL_RULE_IDS)) <= MAX_LINT_RULE_ID_LENGTH


def test_every_rule_enabled_fits_column() -> None:
    config = LintConfigUpdate(enabled_rules=sorted(ALL_RULE_IDS))
    assert config.enabled_rules is not None
    assert len(",".join(config.enabled_rules)) <= _column_length()


def test_accepts_list_at_limit_and_drops_repeats() -> None:
    config = LintConfigUpdate(enabled_rules=[RULE] * MAX_LINT_ENABLED_RULES)
    assert config.enabled_rules == [RULE]


def test_rejects_list_over_limit() -> None:
    with pytest.raises(ValidationError):
        LintConfigUpdate(enabled_rules=[RULE] * (MAX_LINT_ENABLED_RULES + 1))


def test_rejects_rule_id_over_length() -> None:
    with pytest.raises(ValidationError) as excinfo:
        LintConfigUpdate(enabled_rules=["x" * (MAX_LINT_RULE_ID_LENGTH + 1)])
    # The length check fires before the unknown-ID message echoes the value.
    assert "Unknown rule IDs" not in str(excinfo.value)


def test_repeats_keep_first_order() -> None:
    ids = sorted(ALL_RULE_IDS)[:3]
    config = LintConfigUpdate(enabled_rules=[ids[1], ids[0], ids[1], ids[2], ids[0]])
    assert config.enabled_rules == [ids[1], ids[0], ids[2]]


def test_empty_list_still_disables_all_rules() -> None:
    assert LintConfigUpdate(enabled_rules=[]).enabled_rules == []


def test_route_rejects_oversized_list_before_access_check(
    authed_client: tuple[TestClient, AsyncMock],
) -> None:
    client, db = authed_client
    with patch("ontokit.api.routes.lint.verify_project_access", new_callable=AsyncMock) as verify:
        response = client.put(URL, json={"enabled_rules": [RULE] * (MAX_LINT_ENABLED_RULES + 1)})
    assert response.status_code == 422
    verify.assert_not_awaited()
    db.execute.assert_not_awaited()
