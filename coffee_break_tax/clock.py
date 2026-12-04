"""Clocks for the runner.

Clock         real time (optionally scaled), used for real runs.
VirtualClock  discrete-event time for --dry-run. Time only jumps forward when every task is asleep, so a
              45 minute gap takes microseconds and simulated cache expiry is exactly consistent with the
              simulated waiting, however slow the machine is.

All waiting in the runner goes through .sleep(), and the mock providers read .now().
"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import time


class Clock:
    def __init__(self, speedup: float = 1.0) -> None:
        self.speedup = float(speedup)
        self._t0 = time.monotonic()

    def now(self) -> float:
        """Seconds since the clock was created, in experiment time."""
        return (time.monotonic() - self._t0) * self.speedup

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds / self.speedup)

    async def sleep_until(self, t: float) -> None:
        await self.sleep(t - self.now())

    async def drive(self, until: "asyncio.Future | asyncio.Task") -> None:  # real clock needs no driver
        return None


class VirtualClock(Clock):
    def __init__(self) -> None:
        super().__init__(1.0)
        self._t = 0.0
        self._heap: list = []
        self._seq = itertools.count()

    def now(self) -> float:
        return self._t

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self._heap, (self._t + seconds, next(self._seq), fut))
        await fut

    async def drive(self, until: "asyncio.Future | asyncio.Task") -> None:
        """Advance virtual time whenever all other tasks are blocked on a sleep. Run alongside the workload."""
        while not until.done():
            for _ in range(50):  # let ready tasks run to their next await
                await asyncio.sleep(0)
            if until.done():
                break
            if not self._heap:
                continue
            t, _, fut = heapq.heappop(self._heap)
            self._t = max(self._t, t)
            if not fut.done():
                fut.set_result(None)
            while self._heap and self._heap[0][0] <= self._t:  # wake everything due at the same instant
                _, _, f2 = heapq.heappop(self._heap)
                if not f2.done():
                    f2.set_result(None)
