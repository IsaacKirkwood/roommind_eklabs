"""Safety-first planning for whole-house heating, cooling, and ventilation plants."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan, isfinite, log, sqrt
from time import monotonic

MODE_OFF = "off"
MODE_HEAT = "heat"
MODE_COOL = "cool"
MODE_VENTILATE = "fan_only"


def dew_point_celsius(temperature: float, humidity: float) -> float:
    """Return dew point using the Magnus approximation."""
    bounded_rh = min(100.0, max(1.0, humidity))
    alpha = log(bounded_rh / 100.0) + (17.62 * temperature) / (243.12 + temperature)
    return 243.12 * alpha / (17.62 - alpha)


def wet_bulb_celsius(temperature: float, humidity: float) -> float:
    """Estimate outdoor wet-bulb temperature using the Stull approximation."""
    bounded_rh = min(100.0, max(1.0, humidity))
    return (
        temperature * atan(0.151977 * sqrt(bounded_rh + 8.313659))
        + atan(temperature + bounded_rh)
        - atan(bounded_rh - 1.676331)
        + 0.00391838 * bounded_rh**1.5 * atan(0.023101 * bounded_rh)
        - 4.686035
    )


@dataclass(frozen=True)
class WholeHousePlantConfig:
    """Runtime safety and comfort configuration for one central plant."""

    entity_id: str
    operating_mode: str = "auto"
    cooling_type: str = "evaporative"
    cooling_target: float = 24.0
    cooling_start_delta: float = 0.5
    cooling_stop_delta: float = 0.2
    fresh_air_max_outdoor_temperature: float = 22.0
    fresh_air_max_outdoor_humidity: float = 70.0
    fresh_air_requires_cooler_outdoor: bool = True
    fresh_air_min_indoor_temperature: float | None = None
    forecast_precool_enabled: bool = False
    forecast_precool_high_temperature: float = 32.0
    forecast_precool_lead_hours: int = 6
    minimum_outdoor_cooling_temp: float = 18.0
    evaporative_max_outdoor_humidity: float = 70.0
    evaporative_max_indoor_humidity: float = 70.0
    evaporative_humidity_resume_delta: float = 5.0
    evaporative_min_indoor_outdoor_delta: float = 1.0
    minimum_cooling_run_minutes: int = 30
    hot_room_boost_enabled: bool = False
    hot_room_boost_start_delta: float = 1.5
    hot_room_boost_stop_delta: float = 0.5
    hot_room_boost_min_fan_speed: int = 7
    hot_room_boost_house_floor_delta: float = 1.0
    minimum_ventilation_run_minutes: int = 30
    cooling_fan_min_speed: int = 4
    cooling_fan_max_speed: int = 10
    ventilation_fan_speed: int = 4
    refrigerated_dew_point_margin: float = 2.0
    max_continuous_runtime_minutes: int = 240
    feedback_timeout_seconds: int = 300
    stale_after_seconds: int = 180
    require_home_presence: bool = True
    require_occupancy: bool = True
    require_exhaust_ready: bool = False


@dataclass
class WholeHousePlantState:
    """State retained between evaluations."""

    commanded_mode: str = MODE_OFF
    mode_since: float | None = None
    mismatch_since: float | None = None
    commanded_fan_speed: int | None = None
    hot_room_boost_active: bool = False
    humidity_locked_out: bool = False
    runtime_locked_out: bool = False
    ventilation_for_cooling: bool = False


@dataclass(frozen=True)
class WholeHousePlantPlan:
    """One deterministic plant decision."""

    mode: str
    transition: bool
    reason: str
    fault: str | None
    cooling_allowed: bool
    ventilation_allowed: bool
    fresh_air_suitable: bool
    fan_speed: int | None
    fan_speed_changed: bool
    hot_room_boost_active: bool = False


class WholeHousePlantManager:
    """Resolve plant mode with interlocks, environmental limits, and feedback."""

    def __init__(self, config: WholeHousePlantConfig) -> None:
        self.config = config
        self.state = WholeHousePlantState()

    def evaluate(
        self,
        *,
        indoor_temperature: float | None,
        indoor_humidity: float | None,
        outdoor_temperature: float | None,
        outdoor_humidity: float | None,
        home_occupied: bool,
        area_occupied: bool,
        heating_active: bool,
        exhaust_ready: bool,
        outdoor_air_safe: bool,
        ventilation_requested: bool,
        reported_mode: str | None,
        feedback_available: bool,
        feedback_age_seconds: float,
        feedback_pending: bool = False,
        predicted_temperature: float | None = None,
        mpc_cooling_active: bool = False,
        forecast_high_temperature: float | None = None,
        forecast_peak_hours_away: float | None = None,
        hot_room_temperature: float | None = None,
        now: float | None = None,
    ) -> WholeHousePlantPlan:
        """Return the next safe operating mode."""
        timestamp = monotonic() if now is None else now
        if self.config.operating_mode == MODE_OFF:
            self.state.runtime_locked_out = False
        # Invalid sensor payloads must never reach psychrometrics or fan maths.
        indoor_temperature = self._finite(indoor_temperature)
        indoor_humidity = self._finite(indoor_humidity)
        outdoor_temperature = self._finite(outdoor_temperature)
        outdoor_humidity = self._finite(outdoor_humidity)
        hot_room_temperature = self._finite(hot_room_temperature)
        predicted_temperature = self._finite(predicted_temperature)
        boost_delta = (
            self.config.hot_room_boost_stop_delta
            if self.state.hot_room_boost_active
            else self.config.hot_room_boost_start_delta
        )
        self.state.hot_room_boost_active = bool(
            self.config.hot_room_boost_enabled
            and self.config.operating_mode == "auto"
            and hot_room_temperature is not None
            and indoor_temperature is not None
            and indoor_temperature >= self.config.cooling_target - self.config.hot_room_boost_house_floor_delta
            and hot_room_temperature > self.config.cooling_target + boost_delta
        )
        hot_room_boost = self.state.hot_room_boost_active
        if feedback_pending and feedback_available:
            # The transport owns its bounded retry deadline. Do not replace a
            # pending cooling request with Off while that queue is recovering.
            self.state.mismatch_since = None
            fault = None
        else:
            fault = self._feedback_fault(timestamp, reported_mode, feedback_available, feedback_age_seconds)
        hot_day = forecast_high_temperature is not None and forecast_high_temperature > 32.0
        occupied_eligible = (not self.config.require_home_presence or home_occupied or hot_day) and (
            not self.config.require_occupancy or area_occupied
        )
        exhaust_eligible = not self.config.require_exhaust_ready or exhaust_ready
        cooling_allowed, cooling_reason = self._cooling_allowed(
            indoor_temperature,
            indoor_humidity,
            outdoor_temperature,
            outdoor_humidity,
            allow_below_minimum=hot_room_boost,
        )
        ventilation_allowed = (
            occupied_eligible and exhaust_eligible and outdoor_air_safe and feedback_available and not fault
        )
        fresh_air_suitable = self._fresh_air_suitable(
            indoor_temperature,
            outdoor_temperature,
            outdoor_humidity,
            ventilation_allowed,
        )
        forecast_precool = (
            self.config.operating_mode == "auto"
            and self.config.forecast_precool_enabled
            and forecast_high_temperature is not None
            and forecast_high_temperature >= self.config.forecast_precool_high_temperature
            and forecast_peak_hours_away is not None
            and 0 <= forecast_peak_hours_away <= self.config.forecast_precool_lead_hours
            and indoor_temperature is not None
            and outdoor_temperature is not None
            and outdoor_temperature >= indoor_temperature - 0.5
        )
        precool_allowed = False
        if forecast_precool and not hot_room_boost:
            precool_allowed, _ = self._cooling_allowed(
                indoor_temperature,
                indoor_humidity,
                outdoor_temperature,
                outdoor_humidity,
                allow_below_minimum=True,
            )
        effective_cooling_allowed = cooling_allowed or precool_allowed
        # Boost can cool a hot room even when the rest of the house is cooler.
        if hot_room_boost:
            fresh_air_suitable = (
                ventilation_allowed
                and outdoor_temperature is not None
                and hot_room_temperature is not None
                and outdoor_temperature < hot_room_temperature
                and outdoor_humidity is not None
                and outdoor_humidity <= self.config.fresh_air_max_outdoor_humidity
            )

        desired = MODE_OFF
        reason = "idle"
        ventilation_floor = (
            self.config.fresh_air_min_indoor_temperature
            if self.config.fresh_air_min_indoor_temperature is not None
            else self.config.cooling_target + self.config.cooling_stop_delta
        )
        if fault:
            reason = fault
        elif heating_active:
            reason = "heating interlock"
        elif not occupied_eligible:
            reason = "occupancy gate clear"
        elif not exhaust_eligible:
            reason = "open an exhaust path"
        elif not outdoor_air_safe:
            reason = "outdoor air quality lockout"
        elif self.config.operating_mode == MODE_OFF:
            reason = "manually off"
        elif self.state.runtime_locked_out or self._runtime_exceeded(timestamp):
            self.state.runtime_locked_out = True
            fault = "maximum runtime exceeded"
            reason = fault
        elif (
            self._minimum_run_active(timestamp, effective_cooling_allowed)
            and (
                self.state.commanded_mode != MODE_VENTILATE
                or self.config.operating_mode == MODE_VENTILATE
                or ventilation_requested
                or not self.state.ventilation_for_cooling
                or (fresh_air_suitable and indoor_temperature is not None and indoor_temperature > ventilation_floor)
            )
            and not (hot_room_boost and self.state.commanded_mode == MODE_VENTILATE and not fresh_air_suitable)
        ):
            desired = self.state.commanded_mode
            reason = f"minimum {self._mode_name(desired)} run"
        elif self.config.operating_mode == MODE_VENTILATE:
            desired = MODE_VENTILATE
            reason = "fresh air selected"
        elif self.config.operating_mode == MODE_COOL:
            if cooling_allowed:
                desired = MODE_COOL
                reason = "cooling selected"
            else:
                reason = cooling_reason
        elif indoor_temperature is not None:
            start_temperature = (
                max(indoor_temperature, predicted_temperature)
                if mpc_cooling_active and predicted_temperature is not None
                else indoor_temperature
            )
            if self.state.commanded_mode == MODE_COOL:
                cooling_demand = indoor_temperature > self.config.cooling_target + self.config.cooling_stop_delta
            else:
                cooling_demand = start_temperature >= self.config.cooling_target + self.config.cooling_start_delta
            fresh_air_demand = (
                cooling_demand
                if self.config.fresh_air_min_indoor_temperature is None
                else indoor_temperature > self.config.fresh_air_min_indoor_temperature
            )
            if hot_room_boost:
                if fresh_air_suitable:
                    desired = MODE_VENTILATE
                    reason = "upstairs hot-room boost; fresh air preferred"
                elif effective_cooling_allowed:
                    desired = MODE_COOL
                    reason = "upstairs hot-room boost"
                else:
                    reason = cooling_reason
            elif precool_allowed:
                desired = MODE_COOL
                reason = "forecast pre-cooling before hot peak"
            elif fresh_air_suitable and (fresh_air_demand or cooling_demand):
                desired = MODE_VENTILATE
                reason = "fresh air preferred for cooling"
            elif cooling_demand:
                if cooling_allowed:
                    desired = MODE_COOL
                    reason = "evaporative cooling demand"
                elif ventilation_requested and ventilation_allowed:
                    desired = MODE_VENTILATE
                    reason = f"fresh-air request; cooling blocked: {cooling_reason}"
                else:
                    reason = cooling_reason
            elif ventilation_requested and ventilation_allowed:
                desired = MODE_VENTILATE
                reason = "fresh-air request"
            else:
                reason = "cooling target satisfied"
        elif ventilation_requested and ventilation_allowed:
            desired = MODE_VENTILATE
            reason = f"fresh-air request; cooling blocked: {cooling_reason}"
        else:
            reason = cooling_reason

        fan_temperature = (
            max(indoor_temperature, predicted_temperature)
            if (
                indoor_temperature is not None
                and self.state.commanded_mode != MODE_COOL
                and mpc_cooling_active
                and predicted_temperature is not None
            )
            else indoor_temperature
        )
        if hot_room_boost and hot_room_temperature is not None:
            fan_temperature = max(fan_temperature or hot_room_temperature, hot_room_temperature)
        fan_speed = self._fan_speed(
            desired,
            fan_temperature,
            outdoor_cooler=(
                indoor_temperature is not None
                and outdoor_temperature is not None
                and outdoor_temperature < indoor_temperature
            ),
        )
        if hot_room_boost and fan_speed is not None:
            if "hot-room boost" not in reason:
                reason += "; upstairs hot-room boost"
            fan_speed = min(
                self.config.cooling_fan_max_speed,
                max(fan_speed, self.config.hot_room_boost_min_fan_speed),
            )
        transition = desired != self.state.commanded_mode
        fan_speed_changed = desired != MODE_OFF and fan_speed != self.state.commanded_fan_speed
        if transition:
            self.state.commanded_mode = desired
            self.state.mode_since = timestamp if desired != MODE_OFF else None
            self.state.mismatch_since = None
            self.state.ventilation_for_cooling = (
                desired == MODE_VENTILATE and self.config.operating_mode == "auto" and not ventilation_requested
            )
        if desired == MODE_OFF:
            self.state.commanded_fan_speed = None

        return WholeHousePlantPlan(
            mode=desired,
            transition=transition,
            reason=reason,
            fault=fault,
            cooling_allowed=effective_cooling_allowed,
            ventilation_allowed=ventilation_allowed,
            fresh_air_suitable=fresh_air_suitable,
            fan_speed=fan_speed,
            fan_speed_changed=fan_speed_changed,
            hot_room_boost_active=hot_room_boost and desired != MODE_OFF,
        )

    def _fresh_air_suitable(
        self,
        indoor_temperature: float | None,
        outdoor_temperature: float | None,
        outdoor_humidity: float | None,
        ventilation_allowed: bool,
    ) -> bool:
        """Return whether outside air can satisfy cooling demand without water."""
        if (
            not ventilation_allowed
            or indoor_temperature is None
            or outdoor_temperature is None
            or outdoor_humidity is None
        ):
            return False
        return (
            (not self.config.fresh_air_requires_cooler_outdoor or outdoor_temperature < indoor_temperature)
            and outdoor_temperature < self.config.fresh_air_max_outdoor_temperature
            and outdoor_humidity <= self.config.fresh_air_max_outdoor_humidity
        )

    def _minimum_run_active(self, now: float, cooling_allowed: bool) -> bool:
        """Hold an active mode through its minimum run unless a safety gate opens."""
        if self.state.mode_since is None:
            return False
        if self.state.commanded_mode == MODE_COOL:
            minimum = self.config.minimum_cooling_run_minutes
            return cooling_allowed and now - self.state.mode_since < minimum * 60
        if self.state.commanded_mode == MODE_VENTILATE:
            minimum = self.config.minimum_ventilation_run_minutes
            return now - self.state.mode_since < minimum * 60
        return False

    @staticmethod
    def _mode_name(mode: str) -> str:
        return "cooling" if mode == MODE_COOL else "fresh-air"

    def confirm_fan_speed(self, speed: int) -> None:
        """Remember a fan command only after Home Assistant accepts it."""
        self.state.commanded_fan_speed = speed

    def _fan_speed(self, mode: str, indoor_temperature: float | None, *, outdoor_cooler: bool) -> int | None:
        """Choose a MagIQtouch manual fan level from 1 to 10."""
        if mode == MODE_VENTILATE:
            low = min(10, max(1, self.config.ventilation_fan_speed))
            if not outdoor_cooler:
                return low
            high = min(10, max(low, self.config.cooling_fan_max_speed))
        elif mode == MODE_COOL:
            low = min(10, max(1, self.config.cooling_fan_min_speed))
            high = min(10, max(low, self.config.cooling_fan_max_speed))
        else:
            return None
        if indoor_temperature is None or high == low:
            return low
        demand = max(0.0, indoor_temperature - self.config.cooling_target - self.config.cooling_start_delta)
        proportion = min(1.0, demand / 3.5)
        return round(low + (high - low) * proportion)

    def _cooling_allowed(
        self,
        indoor_temp: float | None,
        indoor_humidity: float | None,
        outdoor_temp: float | None,
        outdoor_humidity: float | None,
        *,
        allow_below_minimum: bool = False,
    ) -> tuple[bool, str]:
        if indoor_temp is None or outdoor_temp is None:
            return False, "waiting for temperature data"
        if not allow_below_minimum and outdoor_temp < self.config.minimum_outdoor_cooling_temp:
            return False, "outdoor cooling lockout"
        if self.config.cooling_type == "evaporative":
            if indoor_humidity is None:
                return False, "waiting for indoor humidity"
            humidity_limit = self.config.evaporative_max_indoor_humidity
            if indoor_humidity >= humidity_limit:
                self.state.humidity_locked_out = True
                return False, "indoor humidity limit reached"
            if self.state.humidity_locked_out:
                if indoor_humidity > humidity_limit - self.config.evaporative_humidity_resume_delta:
                    return False, "waiting for indoor humidity to fall"
                self.state.humidity_locked_out = False
            if outdoor_humidity is None:
                return False, "waiting for outdoor humidity"
            if outdoor_humidity > self.config.evaporative_max_outdoor_humidity:
                return False, "outdoor humidity too high for evaporative cooling"
            wet_bulb = wet_bulb_celsius(outdoor_temp, outdoor_humidity)
            if indoor_temp - wet_bulb < self.config.evaporative_min_indoor_outdoor_delta:
                return False, "insufficient evaporative cooling advantage"
        elif self.config.cooling_type == "refrigerated":
            if indoor_humidity is None:
                return False, "waiting for indoor humidity"
            dew_point = dew_point_celsius(indoor_temp, indoor_humidity)
            if self.config.cooling_target < dew_point + self.config.refrigerated_dew_point_margin:
                return False, "dew-point protection"
        return True, "cooling available"

    @staticmethod
    def _finite(value: float | None) -> float | None:
        return value if value is not None and isfinite(value) else None

    def _runtime_exceeded(self, now: float) -> bool:
        return bool(
            self.state.commanded_mode != MODE_OFF
            and self.state.mode_since is not None
            and now - self.state.mode_since >= self.config.max_continuous_runtime_minutes * 60
        )

    def _feedback_fault(
        self,
        now: float,
        reported_mode: str | None,
        available: bool,
        age_seconds: float,
    ) -> str | None:
        if not available:
            return "plant unavailable"
        # Home Assistant's last_updated timestamp means "the state changed",
        # not "the integration is still communicating". A healthy climate
        # entity can remain Off for hours without changing, so its age cannot
        # be used as a liveness signal. Availability plus the post-command
        # mismatch timeout below provide the actionable feedback safeguards.
        _ = age_seconds
        if self.state.commanded_mode == MODE_OFF:
            self.state.mismatch_since = None
            return None
        if reported_mode == self.state.commanded_mode:
            self.state.mismatch_since = None
            return None
        if self.state.mismatch_since is None:
            self.state.mismatch_since = now
            return None
        if now - self.state.mismatch_since >= self.config.feedback_timeout_seconds:
            return "plant failed to follow command"
        return None
