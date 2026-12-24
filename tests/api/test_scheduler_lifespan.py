"""Scheduler lifecycle in FastAPI lifespan: off by default, started on flag, stopped on exit."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from illumination.config.settings import Settings
from illumination.ui.api.app import create_app


def _settings(schema_database_url: str, tmp_path: Path, *, enabled: bool) -> Settings:
    return Settings(
        _env_file=None,
        illumination_database_url=schema_database_url,
        illumination_invite_codes="bb_test=测试用户,bb_other=另一位用户",
        illumination_workspace_root=tmp_path,
        openai_api_key="sk-test-secret",
        illumination_scheduler_enabled=enabled,
    )


def test_scheduler_is_disabled_by_default(
    schema_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("默认配置不应构建调度器")

    monkeypatch.setattr("illumination.runtime.app.build_scheduler", fail)
    settings = _settings(schema_database_url, tmp_path, enabled=False)
    assert settings.illumination_scheduler_enabled is False
    app = create_app(settings, stub=True)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert app.state.scheduler is None

    assert app.state.scheduler is None


def test_enabled_scheduler_registers_three_jobs_in_lifespan(
    schema_database_url: str, tmp_path: Path
) -> None:
    settings = _settings(schema_database_url, tmp_path, enabled=True)
    app = create_app(settings, stub=True)

    scheduler = None
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        scheduler = app.state.scheduler
        assert scheduler is not None
        assert scheduler.running is True
        job_ids = {job.id for job in scheduler.get_jobs()}
        assert job_ids == {"cycle_expiry", "review_todos", "reminders"}

    assert scheduler is not None
    assert scheduler.running is False
    assert app.state.scheduler is None


def test_scheduler_lifecycle_is_repeatable(schema_database_url: str, tmp_path: Path) -> None:
    settings = _settings(schema_database_url, tmp_path, enabled=True)
    app = create_app(settings, stub=True)

    for _ in range(2):
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            scheduler = app.state.scheduler
            assert scheduler is not None
            assert scheduler.running is True
            assert len(scheduler.get_jobs()) == 3

        assert scheduler.running is False
        assert app.state.scheduler is None
