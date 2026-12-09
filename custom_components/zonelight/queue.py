"""Centralized rate-limited, coalescing Zigbee command queue."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from .const import DEFAULT_QUEUE_DELAY_MS
from .models import CommandPriority
from .trace import EventTraceBuffer

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class QueuedCommand:
    """A single command awaiting dispatch on the ZigbeeCommandQueue."""

    coalesce_key: str
    description: str
    action: Callable[[], Awaitable[None]]
    priority: int = CommandPriority.NORMAL
    payload_preview: dict[str, Any] = field(default_factory=dict)
    sequence: int = 0


class ZigbeeCommandQueue:
    """Rate-limited async command queue that prevents Zigbee unicast storms.

    Features:
    - Configurable inter-command spacing (default 350ms).
    - Per-target coalescing: if a new command arrives with the same `coalesce_key`
      before an older pending command is dispatched, the stale command is replaced.
    - Priority ordering: interactive user actions (HIGH) run before background syncs (NORMAL).
    - Universal `dry_run` interception: logs outgoing commands without executing them.
    """

    def __init__(
        self,
        delay_ms: int = DEFAULT_QUEUE_DELAY_MS,
        dry_run: bool = False,
        monotonic_fn: Callable[[], float] | None = None,
        trace: EventTraceBuffer | None = None,
    ) -> None:
        self._delay_s: float = max(0.0, delay_ms / 1000.0)
        self._dry_run: bool = dry_run
        self._monotonic: Callable[[], float] = monotonic_fn or time.monotonic
        self._trace: EventTraceBuffer | None = trace

        self._pending: dict[str, QueuedCommand] = {}
        self._wakeup: asyncio.Event = asyncio.Event()
        self._idle: asyncio.Event = asyncio.Event()
        self._idle.set()

        self._worker_task: asyncio.Task[None] | None = None
        self._running: bool = False
        self._seq_counter: int = 0
        self._last_dispatch_ts: float | None = None
        self._dispatched_count: int = 0
        self._dry_run_log: deque[tuple[str, dict[str, Any]]] = deque(maxlen=500)

    @property
    def delay_s(self) -> float:
        """Inter-command spacing in seconds."""
        return self._delay_s

    @property
    def dry_run(self) -> bool:
        """Whether outgoing commands are logged instead of executed."""
        return self._dry_run

    @dry_run.setter
    def dry_run(self, value: bool) -> None:
        self._dry_run = value

    @property
    def pending_count(self) -> int:
        """Number of coalesced commands currently waiting in the queue."""
        return len(self._pending)

    @property
    def dispatched_count(self) -> int:
        """Total number of commands processed by the worker."""
        return self._dispatched_count

    @property
    def dry_run_log(self) -> list[tuple[str, dict[str, Any]]]:
        """Recorded (description, payload_preview) tuples when dry_run=True."""
        return list(self._dry_run_log)

    def start(self) -> None:
        """Start the background queue worker task."""
        if self._running and self._worker_task is not None and not self._worker_task.done():
            return
        self._running = True
        self._worker_task = asyncio.create_task(
            self._worker_loop(), name="zonelight_zigbee_queue"
        )

    async def stop(self) -> None:
        """Stop the background worker task cleanly."""
        self._running = False
        self._wakeup.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        self._pending.clear()
        self._idle.set()

    async def enqueue(
        self,
        *,
        coalesce_key: str,
        description: str,
        action: Callable[[], Awaitable[None]],
        priority: int = CommandPriority.NORMAL,
        payload_preview: dict[str, Any] | None = None,
    ) -> None:
        """Enqueue a command, coalescing any stale command with the same key."""
        self._seq_counter += 1
        existing = self._pending.get(coalesce_key)
        effective_priority = (
            min(existing.priority, priority) if existing is not None else priority
        )
        self._pending[coalesce_key] = QueuedCommand(
            coalesce_key=coalesce_key,
            description=description,
            action=action,
            priority=effective_priority,
            payload_preview=payload_preview or {},
            sequence=self._seq_counter,
        )
        self._idle.clear()
        if not self._running:
            self.start()
        self._wakeup.set()

    async def wait_until_idle(self) -> None:
        """Wait until all currently queued commands have been processed."""
        await self._idle.wait()

    def _pop_next(self) -> QueuedCommand | None:
        """Pop the highest-priority (and oldest within same priority) command."""
        if not self._pending:
            return None
        next_key = min(
            self._pending,
            key=lambda k: (self._pending[k].priority, self._pending[k].sequence),
        )
        return self._pending.pop(next_key)

    async def _worker_loop(self) -> None:
        """Continuously drain queued commands while enforcing inter-command delay."""
        while self._running:
            if not self._pending:
                self._idle.set()
                self._wakeup.clear()
                await self._wakeup.wait()
                continue

            if self._last_dispatch_ts is not None and self._delay_s > 0:
                elapsed = self._monotonic() - self._last_dispatch_ts
                remaining = self._delay_s - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)

            cmd = self._pop_next()
            if cmd is None:
                continue

            self._last_dispatch_ts = self._monotonic()
            await self._execute(cmd)

    async def _execute(self, cmd: QueuedCommand) -> None:
        """Execute a single command or log it in dry_run mode."""
        self._dispatched_count += 1
        if self._dry_run:
            _LOGGER.info(
                "[ZoneLight DRY-RUN] %s | payload=%s",
                cmd.description,
                cmd.payload_preview,
            )
            self._dry_run_log.append((cmd.description, cmd.payload_preview))
            if self._trace is not None:
                self._trace.record(
                    "queue",
                    "dry_run_dispatch",
                    description=cmd.description,
                    priority=cmd.priority,
                    payload=cmd.payload_preview,
                )
            return

        try:
            _LOGGER.debug(
                "Dispatching Zigbee command: %s | payload=%s",
                cmd.description,
                cmd.payload_preview,
            )
            await cmd.action()
            if self._trace is not None:
                self._trace.record(
                    "queue",
                    "dispatched",
                    description=cmd.description,
                    priority=cmd.priority,
                    payload=cmd.payload_preview,
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Error executing queued Zigbee command: %s", cmd.description)
            if self._trace is not None:
                self._trace.record(
                    "queue",
                    "error",
                    description=cmd.description,
                    error=str(err),
                )
