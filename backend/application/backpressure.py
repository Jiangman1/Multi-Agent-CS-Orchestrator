"""Per-instance admission limit for expensive requests; load balancer/Redis throttling is a deployment concern."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
from backend.domain.errors import DomainError

class Admission:
    def __init__(self, capacity: int):
        self.capacity=capacity
        self._sem=asyncio.Semaphore(capacity)

    @asynccontextmanager
    async def slot(self):
        if not self._sem.locked(): await self._sem.acquire()
        else: raise DomainError('RATE_LIMITED','当前请求较多，请稍后重试',429,True)
        try: yield
        finally: self._sem.release()
