"""FastAPI runtime assembly without importing the upper UI layer."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from illumination.config.settings import Settings, get_settings
from illumination.runtime.composition import build_runtime
from illumination.runtime.jobs import build_scheduler


def create_runtime_app(settings: Settings | None = None, *, stub: bool = False) -> FastAPI:
    """Create the application state through the existing composition root."""
    resolved = settings or get_settings()
    runtime = build_runtime(resolved, stub=stub)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        scheduler = None
        if resolved.illumination_scheduler_enabled:
            scheduler = build_scheduler(runtime, resolved)
            scheduler.start()
            app.state.scheduler = scheduler
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
                app.state.scheduler = None

    app = FastAPI(title="Illumination", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved
    app.state.runtime = runtime
    app.state.scheduler = None
    return app
