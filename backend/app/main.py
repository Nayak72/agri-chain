from contextlib import asynccontextmanager, suppress
import asyncio
import logging
import os
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.core.exceptions import (
    AgriChainException, agri_chain_exception_handler,
    validation_exception_handler, http_exception_handler, generic_exception_handler,
    duplicate_key_exception_handler
)
from app.db.mongodb import connect_to_mongo, close_mongo_connection, supports_transactions
from app.db.indexes import create_indexes, seed_initial_data
from app.api.v1.router import api_router

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.strip().upper(), logging.INFO),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting AgriChain backend...")

    os.makedirs(settings.upload_directory, exist_ok=True)

    app.state.supports_transactions = await connect_to_mongo()
    if not app.state.supports_transactions and not settings.allow_standalone_dev:
        await close_mongo_connection()
        raise RuntimeError("MongoDB transactions required: run a replica set")
    if not app.state.supports_transactions:
        logger.warning("ALLOW_STANDALONE_DEV enabled: writes are not transactional")

    from app.db.mongodb import get_database
    db = get_database()
    await create_indexes(db)
    await seed_initial_data(db)

    from app.services.simulation_worker import (
        create_worker_status,
        reconcile_orphaned_simulation_sessions,
        run_supervised_simulation_worker,
    )
    app.state.simulation_worker_status = create_worker_status()
    app.state.simulation_worker_task = None

    if app.state.supports_transactions:
        try:
            reconciled = await reconcile_orphaned_simulation_sessions(db)
            if reconciled["stopped"]:
                logger.info("Stopped %d orphaned simulation sessions on startup", reconciled["stopped"])
        except Exception:
            logger.warning("Failed to reconcile orphaned simulation sessions on startup", exc_info=True)
        existing_task = getattr(app.state, "simulation_worker_task", None)
        if existing_task is None or existing_task.done():
            app.state.simulation_worker_task = asyncio.create_task(
                run_supervised_simulation_worker(db, app.state.simulation_worker_status)
            )

    logger.info("AgriChain backend started successfully")
    try:
        yield
    finally:
        logger.info("Shutting down AgriChain backend...")
        worker = getattr(app.state, "simulation_worker_task", None)
        if worker:
            worker.cancel()
            with suppress(asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(worker, timeout=10.0)
            app.state.simulation_worker_task = None
        await close_mongo_connection()
    logger.info("AgriChain backend shut down complete")


def create_app() -> FastAPI:
    os.makedirs(settings.upload_directory, exist_ok=True)
    docs_url = "/docs" if settings.docs_enabled else None
    redoc_url = "/redoc" if settings.docs_enabled else None
    openapi_url = "/openapi.json" if settings.docs_enabled else None
    application = FastAPI(
        title=settings.app_name,
        description="Blockchain-Inspired Agricultural Supply Chain and Freight Transportation Management System",
        version="1.0.0",
        redoc_url=redoc_url,
        lifespan=lifespan,
        docs_url=docs_url,
        openapi_url=openapi_url,
    )

    @application.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        import uuid
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.url.path.startswith("/api/v1/auth"):
            response.headers["Cache-Control"] = "no-store"
        return response

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.mount("/uploads", StaticFiles(directory=settings.upload_directory), name="uploads")
    application.add_exception_handler(AgriChainException, agri_chain_exception_handler)
    application.add_exception_handler(HTTPException, http_exception_handler)
    application.add_exception_handler(RequestValidationError, validation_exception_handler)
    application.add_exception_handler(DuplicateKeyError, duplicate_key_exception_handler)
    application.add_exception_handler(Exception, generic_exception_handler)
    application.include_router(api_router, prefix="/api/v1")

    @application.get("/")
    async def root():
        return {
            "name": settings.app_name,
            "version": "1.0.0",
            "docs": "/docs" if settings.docs_enabled else None,
            "health": "/health/live",
        }

    @application.get("/health/live")
    async def health_live():
        return {"status": "ok"}

    @application.get("/health/ready")
    async def health_ready():
        from app.db.mongodb import get_client, get_database
        from app.services.simulation_worker import get_worker_health
        await get_client().admin.command("ping")
        await get_database().command("ping")
        worker = get_worker_health(application)
        return {
            "status": "ready",
            "database": "connected",
            "transactions": getattr(application.state, "supports_transactions", False),
            "worker_running": worker["worker_running"],
            "worker_healthy": worker["worker_healthy"],
        }

    return application


app = create_app()
