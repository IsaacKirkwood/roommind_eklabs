"""Pace central fan changes using acknowledged controller feedback."""

from __future__ import annotations

from dataclasses import dataclass

ACTIVE_MODES = {"cool", "fan_only"}
RESPONSE_SETTLE_SECONDS = 60


@dataclass(frozen=True)
class FanRampPlan:
    mode: str
    speed: int | None
    target: int
    ramping: bool = False
    stopping: bool = False
    waiting: bool = False
    next_step_seconds: int | None = None


class FanRamp:
    """Never advance an unconfirmed step or catch up missed steps in a burst."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.requested: int | None = None
        self.sent_at: float | None = None
        self.confirmed_at: float | None = None

    def command_accepted(self, speed: int, now: float) -> None:
        """HA acceptance starts a step; a later live report confirms it."""
        if speed != self.requested or self.sent_at is None:
            self.requested = speed
            self.sent_at = now
            self.confirmed_at = None

    def evaluate(
        self,
        *,
        target_mode: str,
        target_speed: int | None,
        previous_mode: str,
        reported_mode: str | None,
        reported_speed: int | None,
        feedback_live: bool,
        minimum_speed: int,
        step_minutes: int,
        allow_shutdown_taper: bool,
        now: float,
    ) -> FanRampPlan:
        target = target_speed if target_mode in ACTIVE_MODES and target_speed is not None else 0
        stopping = target_mode == "off" and allow_shutdown_taper and reported_mode in ACTIVE_MODES
        if step_minutes <= 0 or (target == 0 and not stopping):
            self.reset()
            return FanRampPlan(target_mode, target_speed, target)

        # A confirmed physical stop starts a new run at the minimum, rather
        # than reusing the previous run's high-speed request.
        if feedback_live and reported_mode == "off" and self.confirmed_at is not None:
            self.reset()

        if self.requested is None:
            if reported_mode in ACTIVE_MODES and reported_speed is not None and 1 <= reported_speed <= 10:
                self.requested = reported_speed
                self.sent_at = now
                self.confirmed_at = now if feedback_live else None
            elif target:
                speed = min(target, max(1, minimum_speed))
                return FanRampPlan(target_mode, speed, target, ramping=True, waiting=True)
            else:
                self.reset()
                return FanRampPlan("off", None, 0)

        current = self.requested
        if feedback_live and reported_mode in ACTIVE_MODES:
            if reported_speed == current and self.confirmed_at is None:
                self.confirmed_at = now
            elif (
                reported_speed is not None
                and 1 <= reported_speed <= 10
                and reported_speed != current
                and self.confirmed_at is not None
            ):
                # Respect a manual change as the new starting point; do not
                # jump straight back to the old automatic request.
                current = self.requested = reported_speed
                self.sent_at = self.confirmed_at = now

        remaining = None
        if self.sent_at is not None and self.confirmed_at is not None:
            ready_at = max(self.sent_at + step_minutes * 60, self.confirmed_at + RESPONSE_SETTLE_SECONDS)
            remaining = max(0, int(ready_at - now + 0.999))
        waiting = not feedback_live or self.confirmed_at is None
        destination = max(1, minimum_speed) if stopping else target
        speed = current
        if not waiting and remaining == 0:
            if stopping and current <= destination:
                self.reset()
                return FanRampPlan("off", None, 0)
            if current != destination:
                speed += 1 if destination > current else -1
        mode = previous_mode if stopping else target_mode
        return FanRampPlan(
            mode,
            speed,
            target,
            ramping=stopping or speed != target or speed != reported_speed,
            stopping=stopping,
            waiting=waiting or speed != current,
            next_step_seconds=step_minutes * 60 if speed != current else remaining,
        )
