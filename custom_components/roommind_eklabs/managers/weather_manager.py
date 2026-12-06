"""Weather forecast manager for RoomMind."""

from __future__ import annotations

import asyncio
import logging
from math import isfinite
from time import monotonic

from homeassistant.core import HomeAssistant

from ..utils.temp_utils import ha_temp_to_celsius

_LOGGER = logging.getLogger(__name__)


class WeatherManager:
    """Manages weather forecast retrieval and conversion."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._outdoor_forecast: list[dict] = []
        self._forecast_entity = ""
        self._next_fetch = 0.0
        self._last_success: float | None = None

    @property
    def forecast(self) -> list[dict]:
        """Return the current outdoor forecast."""
        return self._outdoor_forecast

    async def async_read_forecast(self, settings: dict) -> list[dict]:
        """Read weather forecast from configured weather entity."""
        weather_entity = settings.get("weather_entity", "")
        now = monotonic()
        if weather_entity != self._forecast_entity:
            self._outdoor_forecast = []
            self._last_success = None
            self._next_fetch = 0.0
            self._forecast_entity = weather_entity
        if not weather_entity:
            self._outdoor_forecast = []
            return []

        if self._last_success is not None and now - self._last_success > 30 * 60:
            self._outdoor_forecast = []
        if now < self._next_fetch:
            return self._outdoor_forecast
        self._next_fetch = now + 60

        # Calling get_forecasts on a missing/unavailable entity makes HA core
        # log a warning (e.g. during startup before the weather integration
        # has loaded, see #326) — skip until the entity is available.
        entity_state = self.hass.states.get(weather_entity)
        if entity_state is None or entity_state.state in ("unavailable", "unknown"):
            _LOGGER.debug(
                "Weather entity %s not available, skipping forecast read",
                weather_entity,
            )
            return self._outdoor_forecast

        # Modern approach: use weather.get_forecasts service (HA 2024.6+)
        try:
            response = await asyncio.wait_for(
                self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": weather_entity, "type": "hourly"},
                    blocking=True,
                    return_response=True,
                ),
                timeout=10,
            )
            entity_data = response.get(weather_entity, {}) if isinstance(response, dict) else {}  # type: ignore[union-attr]
            forecasts = entity_data.get("forecast", []) if isinstance(entity_data, dict) else []
            if isinstance(forecasts, list) and forecasts:
                result = self._convert_forecast_temps(forecasts)  # type: ignore[arg-type]
                self._outdoor_forecast = result
                self._last_success = now
                self._next_fetch = now + 10 * 60
                return result
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "weather.get_forecasts service call failed for %s, falling back to state attributes",
                weather_entity,
            )

        # Fallback: read deprecated state attribute (older HA versions)
        state = self.hass.states.get(weather_entity)
        if state is None:
            return self._outdoor_forecast
        forecast = state.attributes.get("forecast")
        if isinstance(forecast, list):
            result = self._convert_forecast_temps(forecast)
            self._outdoor_forecast = result
            self._last_success = now
            self._next_fetch = now + 10 * 60
            return result
        return self._outdoor_forecast

    def _convert_forecast_temps(self, forecasts: list[dict]) -> list[dict]:
        """Convert forecast temperatures from HA units to Celsius."""
        result = []
        for f in forecasts:
            if not isinstance(f, dict):
                continue
            if "temperature" in f:
                try:
                    temperature = float(f["temperature"])
                except (ValueError, TypeError):
                    continue
                if isfinite(temperature):
                    result.append({**f, "temperature": ha_temp_to_celsius(self.hass, temperature)})
            else:
                result.append(f)
        return result

    @staticmethod
    def extract_cloud_series(forecast: list[dict]) -> list[float | None] | None:
        """Extract cloud_coverage values from forecast entries.

        Returns None if no cloud data is available (clear-sky fallback).
        """
        if not forecast:
            return None
        series: list[float | None] = []
        for entry in forecast:
            cc = entry.get("cloud_coverage")
            try:
                value = float(cc)
                series.append(min(100.0, max(0.0, value)) if isfinite(value) else None)
            except (ValueError, TypeError):
                series.append(None)
        return series if any(v is not None for v in series) else None
