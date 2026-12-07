"""Tests for ZigbeeCommandQueue (rate-limiting, coalescing, priority, dry_run)."""

from __future__ import annotations

import time

from custom_components.zonelight.models import CommandPriority
from custom_components.zonelight.queue import ZigbeeCommandQueue


async def test_queue_rate_limiting_spacing() -> None:
    """Consecutive commands are spaced by at least `delay_ms`."""
    timestamps: list[float] = []
    queue = ZigbeeCommandQueue(delay_ms=60)
    queue.start()

    try:
        for i in range(3):

            async def _act() -> None:
                timestamps.append(time.monotonic())

            await queue.enqueue(
                coalesce_key=f"light:bulb_{i}",
                description=f"cmd_{i}",
                action=_act,
            )

        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert len(timestamps) == 3
    assert timestamps[1] - timestamps[0] >= 0.045
    assert timestamps[2] - timestamps[1] >= 0.045


async def test_queue_coalesces_same_target() -> None:
    """Rapid commands targeting the same coalesce_key collapse into the latest one."""
    executed: list[str] = []
    queue = ZigbeeCommandQueue(delay_ms=40)
    # Do not start yet so we can enqueue multiple items deterministically
    queue._running = True  # noqa: SLF001

    for i in range(5):

        async def _act(val: str = f"v{i}") -> None:
            executed.append(val)

        await queue.enqueue(
            coalesce_key="light:living_room",
            description=f"update_{i}",
            action=_act,
        )

    assert queue.pending_count == 1
    queue._running = False  # noqa: SLF001
    queue.start()
    try:
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert executed == ["v4"]


async def test_queue_priority_ordering() -> None:
    """HIGH priority interactive commands run ahead of NORMAL background updates."""
    order: list[str] = []
    queue = ZigbeeCommandQueue(delay_ms=10)
    queue._running = True  # noqa: SLF001

    async def _normal() -> None:
        order.append("normal")

    async def _high() -> None:
        order.append("high")

    await queue.enqueue(
        coalesce_key="light:bg",
        description="background",
        action=_normal,
        priority=CommandPriority.NORMAL,
    )
    await queue.enqueue(
        coalesce_key="light:interactive",
        description="interactive",
        action=_high,
        priority=CommandPriority.HIGH,
    )

    queue._running = False  # noqa: SLF001
    queue.start()
    try:
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert order == ["high", "normal"]


async def test_queue_dry_run_skips_execution() -> None:
    """dry_run=True logs payloads without executing the underlying action."""
    called = False
    queue = ZigbeeCommandQueue(delay_ms=10, dry_run=True)
    queue.start()

    async def _act() -> None:
        nonlocal called
        called = True

    try:
        await queue.enqueue(
            coalesce_key="light:test",
            description="dry_run_test",
            action=_act,
            payload_preview={"scene_recall": 2},
        )
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert called is False
    assert len(queue.dry_run_log) == 1
    assert queue.dry_run_log[0] == ("dry_run_test", {"scene_recall": 2})
