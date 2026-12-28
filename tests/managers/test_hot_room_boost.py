"""Hot-room demand cannot override moisture, occupancy or equipment gates."""

import pytest

from custom_components.roommind_eklabs.managers.whole_house_plant_manager import (
    MODE_COOL,
    MODE_OFF,
    MODE_VENTILATE,
    WholeHousePlantConfig,
    WholeHousePlantManager,
)


def _manager(**changes):
    return WholeHousePlantManager(
        WholeHousePlantConfig(
            "climate.plant",
            cooling_target=25.0,
            hot_room_boost_enabled=True,
            minimum_cooling_run_minutes=0,
            **changes,
        )
    )


def _plan(manager, **changes):
    values = dict(
        indoor_temperature=25.0,
        hot_room_temperature=28.0,
        indoor_humidity=48.0,
        outdoor_temperature=32.0,
        outdoor_humidity=26.0,
        home_occupied=True,
        area_occupied=True,
        heating_active=False,
        exhaust_ready=True,
        outdoor_air_safe=True,
        ventilation_requested=False,
        reported_mode=MODE_OFF,
        feedback_available=True,
        feedback_age_seconds=0,
        now=1000,
    )
    values.update(changes)
    return manager.evaluate(**values)


def test_hot_room_can_start_cooling_when_house_average_is_satisfied():
    plan = _plan(_manager())
    assert plan.mode == MODE_COOL
    assert plan.fan_speed >= 7
    assert plan.hot_room_boost_active
    assert plan.reason == "upstairs hot-room boost"


def test_boost_hysteresis_stops_at_lower_room_threshold():
    manager = _manager()
    assert _plan(manager, hot_room_temperature=26.6).hot_room_boost_active
    assert _plan(manager, hot_room_temperature=26.0, now=1010).hot_room_boost_active
    assert not _plan(manager, hot_room_temperature=25.5, now=1020).hot_room_boost_active
    assert not _plan(manager, hot_room_temperature=26.0, now=1030).hot_room_boost_active


def test_missing_hot_room_and_cold_house_disable_boost():
    manager = _manager()
    assert _plan(manager).hot_room_boost_active
    assert not _plan(manager, hot_room_temperature=None).hot_room_boost_active
    assert not _plan(manager, indoor_temperature=23.9).hot_room_boost_active


def test_fan_boost_respects_configured_maximum():
    plan = _plan(_manager(cooling_fan_max_speed=6), hot_room_temperature=30.0)
    assert plan.fan_speed == 6


def test_boost_prefers_genuinely_cooler_fresh_air():
    plan = _plan(_manager(), outdoor_temperature=20.0)
    assert plan.mode == MODE_VENTILATE
    assert plan.hot_room_boost_active
    assert plan.fan_speed >= 7


def test_boost_ends_minimum_run_when_air_cannot_cool_hot_room():
    manager = _manager(fresh_air_requires_cooler_outdoor=False, fresh_air_max_outdoor_temperature=28.0)
    manager.state.commanded_mode = MODE_VENTILATE
    manager.state.mode_since = 999
    plan = _plan(manager, outdoor_temperature=28.0, reported_mode=MODE_VENTILATE)
    assert plan.mode == MODE_COOL


@pytest.mark.parametrize(
    "condition",
    [
        {"indoor_humidity": 71.0},
        {"outdoor_humidity": 80.0},
        {"home_occupied": False},
        {"area_occupied": False},
        {"heating_active": True},
        {"exhaust_ready": False},
        {"outdoor_air_safe": False},
        {"feedback_available": False},
    ],
)
def test_boost_obeys_all_safety_gates(condition):
    plan = _plan(_manager(require_exhaust_ready=True), **condition)
    assert plan.mode == MODE_OFF
    assert not plan.hot_room_boost_active


def test_indoor_humidity_stop_and_restart_margin_remain_in_force():
    manager = _manager(evaporative_max_indoor_humidity=60.0)
    assert _plan(manager).mode == MODE_COOL
    assert _plan(manager, indoor_humidity=60.0).mode == MODE_OFF
    assert _plan(manager, indoor_humidity=57.0).mode == MODE_OFF
    assert _plan(manager, indoor_humidity=55.0).mode == MODE_COOL


def test_manual_off_stays_off_even_with_hot_room():
    assert _plan(_manager(operating_mode=MODE_OFF)).mode == MODE_OFF


def test_boost_does_not_remove_evaporative_advantage_guard():
    plan = _plan(_manager(evaporative_min_indoor_outdoor_delta=15.0))
    assert plan.mode == MODE_OFF
    assert plan.reason == "insufficient evaporative cooling advantage"


@pytest.mark.parametrize("outside", [27.7, 28.0, 29.0])
def test_boost_uses_air_cooler_than_hot_room_above_normal_limits(outside):
    manager = _manager(fresh_air_requires_cooler_outdoor=True, fresh_air_max_outdoor_temperature=28.0)
    plan = _plan(manager, hot_room_temperature=30.0, outdoor_temperature=outside)
    assert plan.mode == MODE_VENTILATE
    assert plan.fresh_air_suitable
    assert plan.fan_speed >= 7


def test_boost_waives_evaporative_minimum_only_until_boost_ends():
    manager = _manager(minimum_outdoor_cooling_temp=28.0, fresh_air_max_outdoor_temperature=24.0)
    plan = _plan(manager, outdoor_temperature=27.7, hot_room_temperature=27.0)
    assert plan.mode == MODE_COOL
    assert plan.cooling_allowed
    plan = _plan(manager, outdoor_temperature=27.7, hot_room_temperature=25.5, indoor_temperature=26.0,
                 reported_mode=MODE_COOL, now=1010)
    assert plan.mode == MODE_OFF
    assert not plan.cooling_allowed
