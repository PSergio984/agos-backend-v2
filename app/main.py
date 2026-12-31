import logging

import sentry_sdk
from sentry_sdk.integrations.logging import ignore_logger

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from contextlib import asynccontextmanager
from app.core.config import settings
from app.core.cloudinary import init_cloudinary
from app.core.database import engine

from app.core.rate_limiter import limiter
from app.middleware.registry import register_middleware

from prometheus_fastapi_instrumentator import Instrumentator

from app.api.v1.router import api_router
from app.api.v1.endpoints.websocket import router as ws_router

from app.services import weather_service
# from app.services import database_cleanup_service
from app.core.state import fusion_state_manager
from app.core.scheduler import start_scheduler, shutdown_scheduler


def _before_sentry_send(event, hint):
    """Drop known shutdown/hibernation noise while keeping real app errors."""
    logger_name = event.get("logger")
    exception_values = event.get("exception", {}).get("values", [])

    has_cancelled_error = any(
        value.get("type") == "CancelledError" for value in exception_values
    )
    if has_cancelled_error and logger_name in {
        "sqlalchemy.pool.impl.AsyncAdaptedQueuePool",
        "apscheduler.executors.default",
    }:
        return None

    if logger_name == "asyncio":
        for value in exception_values:
            if (
                value.get("type") == "ConnectionError"
                and "unexpected connection_lost() call" in value.get("value", "")
            ):
                return None

    return event


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    print("🚀 Starting application...")
    if not settings.IOT_API_KEY:
        logger.error("IOT_API_KEY is not configured; device requests will be refused")
    init_cloudinary()
    await weather_service.start()
    # await database_cleanup_service.start()
    # Initialize Fusion Analysis State with latest data
    print("📊 Loading initial fusion analysis state...")
    await fusion_state_manager.start_all_states()
    print("✅ Fusion analysis state loaded.")

    # Start scheduler for daily summary jobs
    start_scheduler()

    yield  # Application runs here

    # Shutdown
    print("🛑 Shutting down application...")
    shutdown_scheduler()
    await weather_service.stop()
    # await database_cleanup_service.stop()
    await engine.dispose()
    print("✅ Database engine disposed.")

sentry_sdk.init(
    dsn=settings.SENTRY_DSN,
    environment=settings.ENVIRONMENT,
    traces_sample_rate=0.2,
    send_default_pii=False,
    before_send=_before_sentry_send,
)

# Suppress noisy, non-actionable SQLAlchemy pool cleanup warnings that happen
# when Render hibernates or Supabase's pooler drops idle connections.
ignore_logger("sqlalchemy.pool.impl.AsyncAdaptedQueuePool")
# Suppress APScheduler job-cancellation noise from host hibernation mid-execution.
ignore_logger("apscheduler.executors.default")

# Create FastAPI app with lifespan
app = FastAPI(
    title="AGOS API",
    version="1.0.0",
    lifespan=lifespan,  # Pass lifespan here
    # Field devices may post JSON without a Content-Type header.
    strict_content_type=False,
)

# Attach rate limiter to app state
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

logger = logging.getLogger(__name__)

@app.exception_handler(Exception)
async def general_exception_handler(request, exc):
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )

register_middleware(app)

# Include routers
app.include_router(ws_router)
app.include_router(api_router)

# Add Prometheus metrics
Instrumentator().instrument(app).expose(app)

# Root endpoints
@app.get("/")
async def root():
    return {"message": "AGOS API is running"}

# Migration commands:
# alembic revision --autogenerate -m "Initial migration"
# alembic upgrade head

# Start Prometheus and Grafana
# docker-compose up

# Visit localhost:3000 to access Grafana dashboard

# To check database size, run the following SQL command in PostgreSQL:
# SELECT pg_size_pretty(pg_database_size('agos_db'));

# uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
