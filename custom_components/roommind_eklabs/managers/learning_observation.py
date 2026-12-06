"""Qualify reported HVAC state before using it as a thermal learning label."""

from __future__ import annotations

from typing import Any


def plant_feedback_is_live(state: Any) -> bool:
    """Cached state and queued/rejected commands cannot identify delivered power."""
    if state is None or state.state in {"unknown", "unavailable"}:
        return False
    attrs = state.attributes
    if attrs.get("controller_connection", "connected") != "connected":
        return False
    if attrs.get("pending_commands") or attrs.get("command_status") in {
        "pending",
        "expired",
        "rejected",
        "last_known",
        "waiting_for_wall_control_release",
    }:
        return False
    return attrs.get("hvac_link_healthy") is not False


def observed_plant_mode(state: Any) -> str | None:
    """Return a confirmed mode; exclude pad preparation and uncertain feedback."""
    if not plant_feedback_is_live(state):
        return None
    attrs = state.attributes
    if attrs.get("controller_preparing"):
        return None
    if state.state == "cool" and (
        attrs.get("controller_cooling_active") is False
        or attrs.get("hvac_action") in {"idle", "off", "fan", "preheating"}
    ):
        return None
    return state.state if state.state in {"off", "cool", "fan_only"} else None


def observed_heating(state: Any) -> bool | None:
    """A thermostat in Heat mode need not be firing its burner."""
    if not plant_feedback_is_live(state):
        return None
    action = state.attributes.get("hvac_action")
    if action is not None:
        if action == "heating":
            return True
        return False if action in {"idle", "off", "fan"} else None
    if state.state in {"on", "heating"}:
        return True
    return False if state.state == "off" else None
