"""FastAPI application entry point for ClipperTV."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware

from clippertv import logs
from clippertv.config import EnvConfig
from clippertv.web.auth import auth_exception_handlers
from clippertv.web.auth_routes import router as auth_router
from clippertv.web.deps import read_over_http
from clippertv.web.email_routes import router as email_router
from clippertv.web.inbound import router as inbound_router
from clippertv.web.people_routes import router as people_router
from clippertv.web.race_routes import router as race_router
from clippertv.web.recap import router as recap_router
from clippertv.web.request_log import RequestLogMiddleware
from clippertv.web.rides import router as rides_router
from clippertv.web.routes import router
from clippertv.web.same_origin import SameOriginMiddleware
from clippertv.web.settings_routes import router as settings_router
from clippertv.web.share import router as share_router
from clippertv.web.static_files import CachedStaticFiles
from clippertv.web.warm import start as start_warming

logs.configure("web")


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    read_over_http()
    start_warming()
    yield


app = FastAPI(
    title="ClipperTV", description="Transit trip dashboard", lifespan=_lifespan
)

# Refuse forged cross-site form posts before any route runs. Sign-in is checked
# per route by the require_auth / current_user dependencies (web/auth.py), so
# static files and refused posts never reach the database.
app.add_middleware(
    SameOriginMiddleware,
    trusted_origins=[EnvConfig.APP_URL],
)

# The dashboard renders its tables into the page; compress them on the way.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Outermost: one wide event per request, refused ones included (logs.py).
app.add_middleware(RequestLogMiddleware)

# Exception handlers for auth redirects
for exc_class, handler in auth_exception_handlers().items():
    app.add_exception_handler(exc_class, handler)

# Static files
app.mount(
    "/static",
    CachedStaticFiles(directory=Path(__file__).parent / "static"),
    name="static",
)

# Routes — auth first, then settings, then dashboard
app.include_router(auth_router)
app.include_router(race_router)
app.include_router(email_router)
app.include_router(people_router)
app.include_router(settings_router)
app.include_router(router)
app.include_router(rides_router)
app.include_router(share_router)
app.include_router(recap_router)
app.include_router(inbound_router)


def run():
    """Run the FastAPI app with uvicorn."""
    import uvicorn

    uvicorn.run("clippertv.web.main:app", host="0.0.0.0", port=8000, reload=True)


if __name__ == "__main__":
    run()
