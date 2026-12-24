"""Complete HTTP application factory for TestClient and ASGI servers."""

from fastapi import FastAPI

from illumination.config.settings import Settings
from illumination.runtime.app import create_runtime_app
from illumination.types.auth import HealthResponse
from illumination.ui.api.agent import router as agent_router
from illumination.ui.api.auth import router as auth_router
from illumination.ui.api.cycles import router as cycles_router
from illumination.ui.api.errors import install_error_handlers
from illumination.ui.api.evidence import router as evidence_router
from illumination.ui.api.goals import router as goals_router
from illumination.ui.api.notifications import router as notifications_router
from illumination.ui.api.reviews import router as reviews_router


def create_app(settings: Settings | None = None, *, stub: bool = False) -> FastAPI:
    app = create_runtime_app(settings, stub=stub)
    install_error_handlers(app)
    app.include_router(auth_router)
    app.include_router(goals_router)
    app.include_router(cycles_router)
    app.include_router(evidence_router)
    app.include_router(reviews_router)
    app.include_router(agent_router)
    app.include_router(notifications_router)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse()

    return app
