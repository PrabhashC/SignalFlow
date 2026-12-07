import json
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from gtm_engine.api import router
from gtm_engine.config import Settings
from gtm_engine.db import build_engine
from gtm_engine.domain.rules import load_rules

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("gtm_engine")
SCHEMA_REVISION = "0007_handoff_feedback"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = build_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(title="GTM Systems Engine", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.settings = settings
    app.state.rules = load_rules(settings.rules_path)
    app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Do not echo submitted PII or secrets in validation errors.
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": list(error["loc"]), "type": error["type"]} for error in exc.errors()
                ]
            },
        )

    @app.exception_handler(SQLAlchemyError)
    async def unavailable_database(request, exc):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable"})

    @app.middleware("http")
    async def request_context(request, call_next):
        # Generate locally rather than trusting arbitrary caller input in logs.
        correlation_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        logger.info(
            json.dumps(
                {
                    "event": "http_request",
                    "correlation_id": correlation_id,
                    "method": request.method,
                    "status": response.status_code,
                }
            )
        )
        return response

    @app.get("/health")
    def health():
        return {"status": "ok", "environment": settings.app_env}

    @app.get("/ready", responses={503: {"description": "Database or schema unavailable"}})
    def ready():
        try:
            with engine.connect() as connection:
                revision = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar()
                if revision != SCHEMA_REVISION:
                    return JSONResponse(status_code=503, content={"status": "not_ready"})
                connection.execute(text("SELECT id FROM source_events LIMIT 0"))
                connection.execute(text("SELECT id FROM workflow_runs LIMIT 0"))
                connection.execute(text("SELECT id FROM action_outbox LIMIT 0"))
                connection.execute(text("SELECT digest FROM rulesets LIMIT 0"))
                connection.execute(text("SELECT worker_id FROM worker_states LIMIT 0"))
                connection.execute(text("SELECT request_key FROM operator_requests LIMIT 0"))
                connection.execute(text("SELECT id FROM review_decisions LIMIT 0"))
                connection.execute(text("SELECT id FROM action_proposals LIMIT 0"))
                connection.execute(text("SELECT id FROM proposal_dispositions LIMIT 0"))
                connection.execute(text("SELECT proposal_id FROM crm_handoffs LIMIT 0"))
                connection.execute(text("SELECT request_id FROM handoff_feedback LIMIT 0"))
        except SQLAlchemyError:
            # Database exceptions can contain credentials, hostnames, or SQL.
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return {"status": "ready", "database": "ok", "schema": SCHEMA_REVISION}

    return app


app = create_app()
