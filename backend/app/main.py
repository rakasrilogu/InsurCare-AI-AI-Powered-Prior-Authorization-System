from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from .config import settings
from .database import Base, engine, SessionLocal
from . import models  # noqa: F401  (register models)
from .routers import auth, requests, analytics, chat, documents, audit, admin, notifications
from .models.agent_run import AgentRun
from .models.pa_request import PARequest
from .models.user import User
from .models.refresh_token import RefreshToken
from contextlib import asynccontextmanager
from .security import create_access_token
from .logging_config import setup_logging
from .services.events import subscribe, unsubscribe
from .services.pipeline_queue import pipeline_pool
from .services.llm_rate_limiter import llm_rate_limiter
from .agents.policy_rag import preload_rag
from jose import jwt, JWTError
from sqlalchemy import text
import asyncio
import logging
import threading
import uuid

setup_logging()
logger = logging.getLogger(__name__)

Base.metadata.create_all(bind=engine)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Warm ChromaDB RAG index and start the auto-scaling worker pool."""
    threading.Thread(target=preload_rag, daemon=True, name="rag-warmup").start()
    pipeline_pool.start()
    try:
        yield
    finally:
        pipeline_pool.stop(timeout=3.0)


app = FastAPI(title="InsurCare AI API", version="1.0.0", lifespan=lifespan)

# ── Request ID middleware for tracing ──────────────────────────────────────────
@app.middleware("http")
async def add_request_id(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", uuid.uuid4().hex[:12])
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(requests.router)
app.include_router(analytics.router)
app.include_router(chat.router)
app.include_router(documents.router)
app.include_router(audit.router)
app.include_router(admin.router)
app.include_router(notifications.router)

@app.get("/")
def root():
    return {"service": "InsurCare AI API", "status": "ok"}

@app.get("/health")
def health():
    db_ok = False
    try:
        db = SessionLocal()
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        pass
    finally:
        db.close()
    return {
        "status": "healthy" if db_ok else "degraded",
        "database": "connected" if db_ok else "unreachable",
        "version": "1.0.0",
        "queue": pipeline_pool.get_stats(),
        "llm_rate_limiter": llm_rate_limiter.stats(),
    }


# Track active WebSocket connections to prevent resource exhaustion
_active_ws_connections: int = 0
_MAX_WS_CONNECTIONS: int = 50
_WS_HEARTBEAT_INTERVAL: float = 25.0


@app.websocket("/ws/agent-runs")
async def websocket_agent_runs(websocket: WebSocket, token: str = Query(...)):
    global _active_ws_connections

    # Validate JWT token
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        user_id = int(payload.get("sub", 0))
    except JWTError:
        await websocket.close(code=1008, reason="Invalid token")
        return

    db_auth = SessionLocal()
    try:
        user = db_auth.query(User).filter(User.id == user_id).first()
        if not user:
            await websocket.close(code=1008, reason="User not found")
            return
        if user.role != "insurer":
            await websocket.close(code=1008, reason="Agent tracking is restricted to insurer users")
            return
        insurer_company = user.company_name
        user_email = user.email
    finally:
        db_auth.close()

    if _active_ws_connections >= _MAX_WS_CONNECTIONS:
        await websocket.close(code=1008, reason="Too many concurrent connections")
        logger.warning("WebSocket connection rejected: limit of %d reached", _MAX_WS_CONNECTIONS)
        return

    _active_ws_connections += 1
    logger.debug("WebSocket connected (active: %d) user=%s", _active_ws_connections, user_email)

    loop = asyncio.get_running_loop()
    q = subscribe(loop)

    try:
        await websocket.accept()

        # Send initial snapshot once on connect
        db = SessionLocal()
        try:
            query = db.query(AgentRun).join(PARequest, AgentRun.request_id == PARequest.id)
            if insurer_company:
                query = query.filter(PARequest.insurance_provider == insurer_company)
            else:
                query = query.filter(False)
            runs = query.order_by(AgentRun.started_at.desc()).limit(20).all()
            snapshot = [
                {
                    "id": r.id,
                    "request_id": r.request_id,
                    "agent_id": r.agent_id,
                    "status": r.status,
                    "confidence": r.confidence,
                    "duration_ms": r.duration_ms,
                }
                for r in runs
            ]
        finally:
            db.close()

        await websocket.send_json({"type": "snapshot", "runs": snapshot})

        # Push real-time events without periodic DB polling
        while True:
            try:
                evt = await asyncio.wait_for(q.get(), timeout=_WS_HEARTBEAT_INTERVAL)
                evt_insurer = evt.get("insurer")
                if insurer_company and evt_insurer == insurer_company:
                    await websocket.send_json(evt)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
            except WebSocketDisconnect:
                break
    except Exception:
        pass
    finally:
        unsubscribe(loop, q)
        _active_ws_connections -= 1
        logger.debug("WebSocket disconnected (active: %d)", _active_ws_connections)
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws/request-status/{request_id}")
async def websocket_request_status(websocket: WebSocket, request_id: int, token: str = Query(...)):
    """Lightweight status stream for both hospital and insurer owners of a request (no insurer-only fields)."""
    global _active_ws_connections
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        user_id = int(payload.get("sub", 0))
    except JWTError:
        await websocket.close(code=1008, reason="Invalid token")
        return

    db_auth = SessionLocal()
    try:
        user = db_auth.query(User).filter(User.id == user_id).first()
        req = db_auth.get(PARequest, request_id)
        if not user or not req:
            await websocket.close(code=1008, reason="Not found")
            return
        if user.role == "hospital":
            if not user.hospital:
                await websocket.close(code=1008, reason="Access denied")
                return
            hospital_user_ids = {
                u.id for u in db_auth.query(User).filter(
                    User.role == "hospital", User.hospital == user.hospital
                ).all()
            }
            if req.user_id not in hospital_user_ids:
                await websocket.close(code=1008, reason="Access denied")
                return
        elif user.role == "insurer":
            if req.insurance_provider != user.company_name:
                await websocket.close(code=1008, reason="Access denied")
                return
        else:
            await websocket.close(code=1008, reason="Access denied")
            return
    finally:
        db_auth.close()

    if _active_ws_connections >= _MAX_WS_CONNECTIONS:
        await websocket.close(code=1008, reason="Too many concurrent connections")
        return

    _active_ws_connections += 1
    loop = asyncio.get_running_loop()
    q = subscribe(loop)
    try:
        await websocket.accept()
        while True:
            try:
                evt = await asyncio.wait_for(q.get(), timeout=_WS_HEARTBEAT_INTERVAL)
                if evt.get("request_id") == request_id:
                    await websocket.send_json({
                        "type": "status_update",
                        "request_id": request_id,
                        "agent_id": evt.get("agent_id"),
                        "status": evt.get("status"),
                        "request_status": evt.get("request_status"),
                    })
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
            except WebSocketDisconnect:
                break
    except Exception:
        pass
    finally:
        unsubscribe(loop, q)
        _active_ws_connections -= 1
        try:
            await websocket.close()
        except Exception:
            pass
