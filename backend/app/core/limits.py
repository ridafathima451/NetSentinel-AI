import threading
from collections.abc import Iterator

from fastapi import HTTPException


_heavy_request_slots = threading.BoundedSemaphore(value=1)


def limit_heavy_requests() -> Iterator[None]:
    if not _heavy_request_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Another resource-intensive task is running. Please retry shortly.",
        )
    try:
        yield
    finally:
        _heavy_request_slots.release()
