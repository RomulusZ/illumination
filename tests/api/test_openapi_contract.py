"""OpenAPI 快照冻结、P0 路由注册、统一错误封装与错误码文档同步。"""

import json
import os
import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app
from illumination.ui.api.errors import _STATUS_BY_CODE

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "docs" / "openapi.json"
ERROR_CODES_DOC = ROOT / "docs" / "api-error-codes.md"
PROTOCOL_CODES = {"invalid_request", "internal_error", "not_found", "http_error"}

# P0 必须稳定暴露的路径；新增能力先更新快照，再补到这里。
REQUIRED_PATHS = {
    "/health",
    "/api/v1/auth/login",
    "/api/v1/agent/intake",
    "/api/v1/agent/intake/{thread_id}/resume",
    "/api/v1/cycles",
    "/api/v1/cycles/current",
    "/api/v1/cycles/{cycle_id}/activate",
    "/api/v1/cycles/{cycle_id}/actions",
    "/api/v1/cycles/{cycle_id}/close",
    "/api/v1/cycles/{cycle_id}/review",
    "/api/v1/actions/{action_id}/complete",
    "/api/v1/evidence",
    "/api/v1/sync/offline",
    "/api/v1/goals/lock",
    "/api/v1/goals/current",
    "/api/v1/goals/{goal_id}",
    "/api/v1/goals/{goal_id}/transitions",
    "/api/v1/goals/{goal_id}/versions/{version_no}",
    "/api/v1/goals/{goal_id}/evidence/confirmed-count",
}


def _app() -> FastAPI:
    settings = Settings(
        _env_file=None,
        illumination_invite_codes="bb_test=测试用户",
        openai_api_key="sk-test-secret",
    )
    return create_app(settings, stub=True)


def test_openapi_snapshot_changes_require_explicit_regeneration() -> None:
    current = _app().openapi()
    if os.environ.get("ILLUMINATION_UPDATE_OPENAPI") == "1":
        SNAPSHOT.write_text(
            json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    assert SNAPSHOT.exists(), "缺少 docs/openapi.json；先设 ILLUMINATION_UPDATE_OPENAPI=1 生成"
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert current == expected, (
        "OpenAPI 契约已变化；确认变更后设 ILLUMINATION_UPDATE_OPENAPI=1 重新生成快照"
    )


def test_p0_routes_are_registered() -> None:
    paths = set(_app().openapi()["paths"])
    missing = REQUIRED_PATHS - paths
    assert not missing, f"P0 路由缺失：{sorted(missing)}"


def test_error_envelope_is_stable_and_leaks_nothing() -> None:
    with TestClient(_app()) as client:
        unauthenticated = client.get("/api/v1/goals/current")
        unknown = client.get("/api/v1/does-not-exist")

    assert unauthenticated.status_code == 401
    body = unauthenticated.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "authentication_required"
    assert isinstance(body["error"]["message"], str)
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "not_found"
    for payload in (unauthenticated.text, unknown.text):
        assert "traceback" not in payload.lower()
        assert "sk-test-secret" not in payload


def test_error_code_document_matches_runtime_mapping() -> None:
    document = ERROR_CODES_DOC.read_text(encoding="utf-8")
    documented = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", document))
    expected = set(_STATUS_BY_CODE) | PROTOCOL_CODES
    for code in sorted(expected):
        assert f"`{code}`" in document, f"错误码文档缺少 {code}"
    assert documented == expected, "错误码文档与运行时不一致，需同步增删"
