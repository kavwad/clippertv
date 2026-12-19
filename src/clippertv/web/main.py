"""FastAPI application entry point for ClipperTV."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.authentication import AuthenticationMiddleware

from clippertv.config import EnvConfig
from clippertv.web.auth import AccessAuthBackend, auth_exception_handlers
from clippertv.web.auth_routes import router as auth_router
from clippertv.web.routes import router
from clippertv.web.same_origin import SameOriginMiddleware
from clippertv.web.settings_routes import router as settings_router

app = FastAPI(title="ClipperTV", description="Transit trip dashboard")

# Authentication middleware — populates request.user on every request
app.add_middleware(AuthenticationMiddleware, backend=AccessAuthBackend())  # type: ignore[arg-type]

# Added last so it runs first: refuse forged cross-site form posts before auth.
# ty can't match Starlette's ParamSpec middleware factory, as with auth above.
app.add_middleware(
    SameOriginMiddleware,
    trusted_origins=[EnvConfig.APP_URL],
)

# Exception handlers for auth redirects
for exc_class, handler in auth_exception_handlers().items():
    app.add_exception_handler(exc_class, handler)

# Static files
app.mount(
    "/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static"
)

# Routes — auth first, then settings, then dashboard
app.include_router(auth_router)
app.include_router(settings_router)
app.include_router(router)


def run():
    """Run the FastAPI app with uvicorn."""
    import uvicorn

    uvicorn.run("clippertv.web.main:app", host="0.0.0.0", port=8000, reload=True)


if __name__ == "__main__":
    run()
