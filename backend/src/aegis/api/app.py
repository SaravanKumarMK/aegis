"""FastAPI app factory. ``uvicorn aegis.api.app:app`` in containers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from aegis.adapters import load_settings, make_dispatcher
from aegis.api.deps import ApiDeps, SessionBusy
from aegis.api.routers import demo, runs, status
from aegis.clients.reveal import RevealClient
from aegis.clients.testbed import TestbedClient
from aegis.core.config import Settings
from aegis.core.errors import AegisError
from aegis.core.logging import configure_logging, get_logger
from aegis.persistence import Repo, create_pool, migrate

log = get_logger(__name__)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content={"error": {"code": code, "message": message}})


def client_ip(request: Request, trusted_hops: int = 0) -> str:
    """The visitor's address for rate limiting.

    X-Forwarded-For is client-controlled except for the entries appended by
    proxies we run behind. With ``trusted_hops`` = N (Vercel, then Cloud Run's
    front end), the client is the Nth entry from the right; anything to its left
    could be forged. With 0 the header is ignored and the TCP peer is used.
    """
    if trusted_hops > 0:
        hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",")]
        hops = [h for h in hops if h]
        if len(hops) >= trusted_hops:
            return hops[-trusted_hops][:64]
    return request.client.host if request.client else "unknown"


def install(app: FastAPI, settings: Settings) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-Aegis-Session"],
        max_age=600,
    )

    @app.middleware("http")
    async def rate_limit(request: Request,
                         call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path.startswith("/api/") and request.method != "OPTIONS":
            deps: ApiDeps = request.app.state.deps
            cost = 3.0 if request.method != "GET" else 1.0
            if not deps.limiter.allow(client_ip(request, deps.settings.trusted_proxy_hops), cost):
                return _error(429, "RATE_LIMITED", "Too many requests. Wait a moment")
        return await call_next(request)

    @app.exception_handler(SessionBusy)
    async def busy(_: Request, exc: SessionBusy) -> JSONResponse:
        return status.busy_response(exc)

    @app.exception_handler(AegisError)
    async def aegis_error(_: Request, exc: AegisError) -> JSONResponse:
        if exc.http_status >= 500:
            log.error("request failed", code=exc.code, error=exc.message)
        return _error(exc.http_status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        return _error(422, "VALIDATION_FAILED", f"Invalid request: {where or 'body'}")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, "HTTP_" + str(exc.status_code), str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", error_type=type(exc).__name__)
        return _error(500, "INTERNAL", "Something went wrong on our side")

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    for module in (status, demo, runs):
        app.include_router(module.router)


def create_app(deps: ApiDeps | None = None, settings: Settings | None = None) -> FastAPI:
    """With ``deps`` (tests) nothing is built; otherwise the lifespan builds
    the real pool, clients and dispatcher and fails closed on bad config."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if deps is not None:
            app.state.deps = deps
            yield
            return
        s = settings or await load_settings()
        s.require("api")
        configure_logging(s.log_level)
        pool = await create_pool(s.database_url.get_secret_value(),
                                 statement_timeout_ms=s.db_statement_timeout_ms)
        await migrate(pool)
        repo = Repo(pool)
        keyring = s.keyring()
        testbed = TestbedClient(s.testbed_agent_url, keyring)
        reveal = RevealClient(s.testbed_agent_url, keyring)
        dispatcher = make_dispatcher(s, repo)
        app.state.deps = ApiDeps(settings=s, repo=repo, testbed=testbed, reveal=reveal,
                                 dispatcher=dispatcher)
        try:
            yield
        finally:
            await testbed.aclose()
            await reveal.aclose()
            close = getattr(dispatcher, "aclose", None)
            if close is not None:
                await close()
            await pool.close()

    app = FastAPI(title="Aegis", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    # CORS origins are needed before the lifespan runs, so read them from the env.
    install(app, deps.settings if deps is not None else (settings or Settings()))
    return app


app = create_app()
