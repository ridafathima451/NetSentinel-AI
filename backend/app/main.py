import logging
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.core.auth import require_authenticated_user, validate_auth_configuration
from app.db.init_db import initialize_database_on_startup
from app.api import (
    health,
    datasets,
    analysis,
    models,
    alerts,
    investigations,
    assistant,
    reports,
    topology,
    monitoring,
)
from app.services.monitoring_adapter import live_monitoring_service
from app.services.storage import storage

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("netsentinel")

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing NetSentinel AI backend...")
    validate_auth_configuration()
    storage.validate_configuration()
    initialize_database_on_startup()
    logger.info("Database startup check completed successfully.")
    yield
    logger.info("Shutting down NetSentinel AI backend...")
    live_monitoring_service.stop()
    monitoring.shutdown_interface_telemetry_session()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description=(
        "Intelligent Network Anomaly Detection and Cybersecurity Investigation Platform. "
        "Provides machine learning analytics, unsupervised anomaly detection (Isolation Forest), "
        "supervised classification (Random Forest), explainable AI (feature attribution), "
        "incident correlation, and evidence-grounded AI assistance."
    ),
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

# Strict CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Global exception handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(
        "Unhandled error processing %s %s (%s)",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please consult backend logs."},
    )

# Register routers
api_prefix = settings.API_PREFIX
app.include_router(health.router, prefix=api_prefix)
protected = [Depends(require_authenticated_user)]
app.include_router(datasets.router, prefix=api_prefix, dependencies=protected)
app.include_router(analysis.router, prefix=api_prefix, dependencies=protected)
app.include_router(models.router, prefix=api_prefix, dependencies=protected)
app.include_router(alerts.router, prefix=api_prefix, dependencies=protected)
app.include_router(investigations.router, prefix=api_prefix, dependencies=protected)
app.include_router(assistant.router, prefix=api_prefix, dependencies=protected)
app.include_router(reports.router, prefix=api_prefix, dependencies=protected)
app.include_router(topology.router, prefix=api_prefix, dependencies=protected)
app.include_router(monitoring.router, prefix=api_prefix)

@app.get("/", dependencies=protected)
def root():
    return {
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "health": f"{api_prefix}/health",
    }
