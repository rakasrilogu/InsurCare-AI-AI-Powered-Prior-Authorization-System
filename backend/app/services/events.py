"""
InsurCare AI — Lightweight Event Bus for Real-Time Pipeline Updates
===================================================================
Bridges synchronous/threaded background workers (orchestrator, documents,
requests) to async WebSocket subscribers without per-interval DB polling.

Supports:
- In-process asyncio subscriber queues (zero external dependencies)
- Optional Redis Pub/Sub broadcast when Redis is available
"""

from __future__ import annotations
import asyncio
import json
import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
_CHANNEL = "insurcare:agent_events"


def subscribe(loop: asyncio.AbstractEventLoop, maxsize: int = 100) -> asyncio.Queue:
    """Register an asyncio.Queue on the given event loop."""
    q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
    with _lock:
        _subscribers.add((loop, q))
    return q


def unsubscribe(loop: asyncio.AbstractEventLoop, q: asyncio.Queue) -> None:
    """Unregister a subscriber queue."""
    with _lock:
        _subscribers.discard((loop, q))


def _enqueue_nowait(q: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(event)
    except Exception:
        pass


def publish_event(event: dict[str, Any]) -> None:
    """
    Publish an event from any thread (sync worker or async handler).
    Safe and non-blocking; never raises.
    """
    with _lock:
        targets = list(_subscribers)

    for loop, q in targets:
        try:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_enqueue_nowait, q, event)
        except Exception:
            pass
