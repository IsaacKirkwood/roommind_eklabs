"""Learning must use delivered, fresh HVAC state rather than intent."""

from types import SimpleNamespace

import pytest

from custom_components.roommind_eklabs.managers.learning_observation import (
    observed_heating,
    observed_plant_mode,
)


def state(mode, **attributes):
    return SimpleNamespace(state=mode, attributes=attributes)


@pytest.mark.parametrize(
    "attrs",
    [
        {"controller_connection": "reconnecting"},
        {"pending_commands": ["power=on"]},
        {"command_status": "expired"},
        {"hvac_link_healthy": False},
        {"controller_preparing": True},
        {"controller_cooling_active": False},
        {"hvac_action": "idle"},
    ],
)
def test_unconfirmed_cooling_never_trains(attrs):
    assert observed_plant_mode(state("cool", **attrs)) is None


def test_confirmed_cooling_and_legacy_modes():
    assert observed_plant_mode(state("cool", controller_cooling_active=True)) == "cool"
    assert observed_plant_mode(state("off")) == "off"
    assert observed_plant_mode(state("fan_only")) == "fan_only"
    assert observed_plant_mode(None) is None


def test_heat_mode_is_not_evidence_of_burner_output():
    assert observed_heating(state("heat", hvac_action="idle")) is False
    assert observed_heating(state("heat", hvac_action="heating")) is True
    assert observed_heating(state("heat")) is None
    assert observed_heating(state("on")) is True
