"""EKF training accumulation and batching for RoomMind."""

from __future__ import annotations

import logging
from math import isfinite
from typing import TYPE_CHECKING

from ..const import EKF_UPDATE_MIN_DT

if TYPE_CHECKING:
    from ..control.thermal_model import RoomModelManager

_LOGGER = logging.getLogger(__name__)


class EkfTrainingManager:
    """Manages EKF training accumulation and batched updates per room."""

    def __init__(self, model_manager: RoomModelManager) -> None:
        self._model_manager = model_manager
        self._accumulated_dt: dict[str, float] = {}
        self._accumulated_mode: dict[str, str] = {}
        self._accumulated_pf: dict[str, float] = {}
        self._accumulated_shared_heat: dict[str, float] = {}
        self._accumulated_inputs: dict[str, dict[str, float]] = {}
        self._last_sample_at: dict[str, float] = {}
        self.last_temps: dict[str, float] = {}

    def set_model_manager(self, model_manager: RoomModelManager) -> None:
        """Update the model manager reference (used after full thermal reset)."""
        self._model_manager = model_manager

    def flush(
        self,
        area_id: str,
        current_temp: float,
        T_outdoor: float,
        can_heat: bool,
        can_cool: bool,
        q_solar: float,
        q_residual: float = 0.0,
        shading_factor: float = 1.0,
        q_occupancy: float = 0.0,
        q_shared_heat: float = 0.0,
    ) -> None:
        """Flush accumulated EKF update (on mode change or window open)."""
        accumulated = self._accumulated_dt.pop(area_id, 0.0)
        prev_mode = self._accumulated_mode.pop(area_id, None)
        pf = self._accumulated_pf.pop(area_id, 1.0)
        shared_heat = self._accumulated_shared_heat.pop(area_id, q_shared_heat)
        inputs = self._accumulated_inputs.pop(area_id, {})
        if accumulated > 0 and prev_mode is not None:
            self._model_manager.update(
                area_id,
                current_temp,
                inputs.get("outdoor", T_outdoor),
                prev_mode,
                accumulated,
                can_heat=can_heat,
                can_cool=can_cool,
                power_fraction=pf,
                q_solar=inputs.get("solar", q_solar * shading_factor),
                q_residual=inputs.get("residual", q_residual),
                q_occupancy=inputs.get("occupancy", q_occupancy),
                q_shared_heat=shared_heat,
            )

    def process(
        self,
        area_id: str,
        current_temp: float,
        T_outdoor: float,
        ekf_mode: str | None,
        ekf_pf: float,
        window_open: bool,
        raw_open: bool,
        q_residual: float,
        shading_factor: float,
        q_solar: float,
        can_heat: bool,
        can_cool: bool,
        dt_minutes: float,
        q_occupancy: float = 0.0,
        q_shared_heat: float = 0.0,
        timestamp: float | None = None,
    ) -> None:
        """Process an EKF training step for a room.

        Contains the full training decision tree: window open, raw open
        (within delay), unobservable mode, or normal accumulation.
        """
        if not all(isfinite(value) for value in (current_temp, T_outdoor, ekf_pf, dt_minutes)):
            self.pause(area_id)
            return
        if timestamp is not None:
            previous = self._last_sample_at.get(area_id)
            elapsed = timestamp - previous if previous is not None else 0.0
            if previous is None or not 0 < elapsed <= 180:
                self.pause(area_id, current_temp)
                self._last_sample_at[area_id] = timestamp
                if window_open or raw_open:
                    self._model_manager.update_window_open(
                        area_id,
                        current_temp,
                        T_outdoor,
                        0.0,
                        learn_k_window=window_open and q_residual == 0.0,
                    )
                return
            self._last_sample_at[area_id] = timestamp
            dt_minutes = elapsed / 60.0
            if ekf_mode is None or self._accumulated_mode.get(area_id, ekf_mode) != ekf_mode:
                # Neither a missing observation nor a mode transition identifies
                # when the disturbance began. Discard the mixed interval.
                self.pause(area_id, current_temp)
                self._last_sample_at[area_id] = timestamp
                return
        if window_open or raw_open:
            self.flush(
                area_id,
                current_temp,
                T_outdoor,
                can_heat,
                can_cool,
                q_solar,
                q_residual=q_residual,
                shading_factor=shading_factor,
                q_occupancy=q_occupancy,
                q_shared_heat=q_shared_heat,
            )
            self._accumulated_dt.pop(area_id, None)
            self._accumulated_mode.pop(area_id, None)
            self._accumulated_pf.pop(area_id, None)
            self._accumulated_shared_heat.pop(area_id, None)
            # Always track temperature state to prevent stale _x[0]
            # when normal learning resumes.  Only learn k_window when
            # the signal is clean (no residual heat).
            self._model_manager.update_window_open(
                area_id,
                current_temp,
                T_outdoor,
                dt_minutes,
                learn_k_window=(window_open and q_residual == 0.0),
            )
        elif ekf_mode is None:
            self.flush(
                area_id,
                current_temp,
                T_outdoor,
                can_heat,
                can_cool,
                q_solar,
                q_residual=q_residual,
                shading_factor=shading_factor,
                q_occupancy=q_occupancy,
                q_shared_heat=q_shared_heat,
            )
            self._accumulated_dt.pop(area_id, None)
            self._accumulated_mode.pop(area_id, None)
            self._accumulated_pf.pop(area_id, None)
            self._accumulated_shared_heat.pop(area_id, None)
        else:
            prev_mode = self._accumulated_mode.get(area_id)
            if prev_mode is not None and prev_mode != ekf_mode:
                self.flush(
                    area_id,
                    current_temp,
                    T_outdoor,
                    can_heat,
                    can_cool,
                    q_solar,
                    q_residual=q_residual,
                    shading_factor=shading_factor,
                    q_occupancy=q_occupancy,
                    q_shared_heat=q_shared_heat,
                )

            old_dt = self._accumulated_dt.get(area_id, 0.0)
            new_dt = old_dt + dt_minutes
            if new_dt > 0:
                old_pf = self._accumulated_pf.get(area_id, 1.0)
                self._accumulated_pf[area_id] = (old_pf * old_dt + ekf_pf * dt_minutes) / new_dt
                old_shared = self._accumulated_shared_heat.get(area_id, q_shared_heat)
                self._accumulated_shared_heat[area_id] = (old_shared * old_dt + q_shared_heat * dt_minutes) / new_dt
                inputs = self._accumulated_inputs.setdefault(area_id, {})
                for key, value in {
                    "outdoor": T_outdoor,
                    "solar": q_solar * shading_factor,
                    "residual": q_residual,
                    "occupancy": q_occupancy,
                }.items():
                    inputs[key] = (inputs.get(key, value) * old_dt + value * dt_minutes) / new_dt
            self._accumulated_dt[area_id] = new_dt
            self._accumulated_mode[area_id] = ekf_mode

            if self._accumulated_dt[area_id] >= EKF_UPDATE_MIN_DT:
                pf = self._accumulated_pf.pop(area_id, 1.0)
                shared_heat = self._accumulated_shared_heat.pop(area_id, q_shared_heat)
                inputs = self._accumulated_inputs.pop(area_id, {})
                self._model_manager.update(
                    area_id,
                    current_temp,
                    inputs.get("outdoor", T_outdoor),
                    ekf_mode,
                    self._accumulated_dt[area_id],
                    can_heat=can_heat,
                    can_cool=can_cool,
                    power_fraction=pf,
                    q_solar=inputs.get("solar", q_solar * shading_factor),
                    q_residual=inputs.get("residual", q_residual),
                    q_occupancy=inputs.get("occupancy", q_occupancy),
                    q_shared_heat=shared_heat,
                )
                self._accumulated_dt[area_id] = 0.0

        self.last_temps[area_id] = current_temp

    def clear(self, area_id: str) -> None:
        """Clear accumulated EKF state for a room."""
        self._accumulated_dt.pop(area_id, None)
        self._accumulated_mode.pop(area_id, None)
        self._accumulated_pf.pop(area_id, None)
        self._accumulated_shared_heat.pop(area_id, None)
        self._accumulated_inputs.pop(area_id, None)
        self._last_sample_at.pop(area_id, None)

    def pause(self, area_id: str, temperature: float | None = None) -> None:
        """Discard an unobservable interval without resetting learned parameters."""
        self.clear(area_id)
        if temperature is not None and isfinite(temperature):
            self._model_manager.rebase_temperature(area_id, temperature)
            self.last_temps[area_id] = temperature

    def remove_room(self, area_id: str) -> None:
        """Clean up all state for a removed room."""
        self.clear(area_id)
        self.last_temps.pop(area_id, None)
