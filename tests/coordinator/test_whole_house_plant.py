"""Coordinator tests for the single-zone whole-house plant."""

from datetime import timedelta
from unittest.mock import ANY, AsyncMock, call

import pytest
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
from homeassistant.util import dt as dt_util

from .conftest import _create_coordinator


def test_remaining_daily_forecast_peak_ignores_tomorrow_and_past(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    now = dt_util.as_local(dt_util.utcnow())
    today_hour = now.replace(hour=23, minute=0, second=0, microsecond=0)
    if today_hour <= now:
        # Near midnight there is no remaining hourly slot today.
        assert coordinator._remaining_daily_forecast_peak([]) == (None, None)
        return
    tomorrow = today_hour + timedelta(hours=2)
    high, hours = coordinator._remaining_daily_forecast_peak(
        [
            {"datetime": today_hour.isoformat(), "temperature": 34.0},
            {"datetime": tomorrow.isoformat(), "temperature": 40.0},
            {"datetime": (now - timedelta(hours=1)).isoformat(), "temperature": 42.0},
        ]
    )
    assert high == 34.0
    assert hours is not None and 0 <= hours <= 24


@pytest.fixture(autouse=True)
def _skip_plant_command_settle(monkeypatch):
    monkeypatch.setattr(
        "custom_components.roommind_eklabs.coordinator.PLANT_COMMAND_SETTLE_SECONDS",
        0,
    )


def _settings(**overrides) -> dict:
    plant = {
        "enabled": True,
        "fan_ramp_step_minutes": 0,
        "entity_id": "climate.magiqtouch_zone_1",
        "cooling_target": 24.0,
        "temperature_sensors": ["sensor.living_temperature"],
        "temperature_offsets": {"sensor.living_temperature": -1.0},
        "indoor_humidity_sensor": "sensor.living_humidity",
        "home_presence_entities": ["person.isaac"],
        "occupancy_entities": ["binary_sensor.downstairs_presence"],
    }
    plant.update(overrides)
    return {"whole_house_plant": plant}


def test_house_sensor_change_rebases_instead_of_learning_a_fake_jump(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 32
    settings = _settings()
    states = {
        "sensor.living_temperature": State("sensor.living_temperature", "27", {"unit_of_measurement": "°C"}),
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
    }
    hass.states.get = states.get
    for _ in range(2):
        temp = coordinator._read_whole_house_temperature({}, settings)
        coordinator._update_whole_house_model(temp, settings)
    coordinator._ekf_training._accumulated_dt["__whole_house_plant__"] = 1
    settings["whole_house_plant"]["temperature_offsets"]["sensor.living_temperature"] = -3
    temp = coordinator._read_whole_house_temperature({}, settings)
    coordinator._update_whole_house_model(temp, settings)
    assert "__whole_house_plant__" not in coordinator._ekf_training._accumulated_dt
    assert coordinator._model_manager.get_n_observations("__whole_house_plant__") == 0


def test_all_stale_house_sensors_do_not_fall_back_to_unrelated_rooms(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.states.get.return_value = State(
        "sensor.living_temperature", "27", last_reported=dt_util.utcnow() - timedelta(hours=1)
    )
    assert coordinator._read_whole_house_temperature({"room": {"current_temp": 25}}, _settings()) is None


@pytest.mark.asyncio
async def test_three_minute_ramp_uses_confirmed_steps_and_reports_final_target(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    clock = [0.0]
    coordinator._fan_ramp_clock = lambda: clock[0]
    coordinator.outdoor_temp_effective = 30
    coordinator.outdoor_humidity = 40
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "person.isaac": State("person.isaac", "home"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()
    settings = _settings(fan_ramp_step_minutes=3)
    await coordinator._async_control_whole_house_plant({}, settings)
    assert coordinator._whole_house_plant_live["requested_fan_speed"] == 4
    assert coordinator._whole_house_plant_live["target_fan_speed"] == 8
    states["climate.magiqtouch_zone_1"] = State("climate.magiqtouch_zone_1", "cool", {"fan_mode": "4"})
    for now in (30, 179):
        clock[0] = now
        await coordinator._async_control_whole_house_plant({}, settings)
    assert coordinator._whole_house_plant_live["requested_fan_speed"] == 4
    clock[0] = 180
    await coordinator._async_control_whole_house_plant({}, settings)
    assert coordinator._whole_house_plant_live["requested_fan_speed"] == 5
    fan_calls = [c.args[2]["fan_mode"] for c in hass.services.async_call.await_args_list if c.args[1] == "set_fan_mode"]
    assert fan_calls == ["4", "5"]


@pytest.mark.asyncio
async def test_shutdown_taper_preserves_runtime_and_humidity_stop_is_immediate(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    clock = [0.0]
    coordinator._fan_ramp_clock = lambda: clock[0]
    coordinator.outdoor_temp_effective = 30
    coordinator.outdoor_humidity = 40
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "cool", {"fan_mode": "8"}),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "person.isaac": State("person.isaac", "home"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()
    settings = _settings(fan_ramp_step_minutes=3, minimum_cooling_run_minutes=0)
    await coordinator._async_control_whole_house_plant({}, settings)
    since = coordinator._whole_house_plant_manager.state.mode_since
    states["sensor.living_temperature"] = State("sensor.living_temperature", "25", {"unit_of_measurement": "°C"})
    clock[0] = 180
    await coordinator._async_control_whole_house_plant({}, settings)
    live = coordinator._whole_house_plant_live
    assert live["fan_stopping"] is True
    assert live["target_mode"] == "off"
    assert live["requested_mode"] == "cool" and live["requested_fan_speed"] == 7
    assert coordinator._whole_house_plant_manager.state.mode_since == since
    states["sensor.living_humidity"] = State("sensor.living_humidity", "75")
    clock[0] = 181
    await coordinator._async_control_whole_house_plant({}, settings)
    assert coordinator._whole_house_plant_live["requested_mode"] == "off"
    assert coordinator._whole_house_plant_live["fan_stopping"] is False


def test_shared_house_average_prefers_canonical_settings(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    settings = _settings()
    settings["whole_house_average"] = {
        "temperature_sensors": ["sensor.house_average"],
        "temperature_offsets": {"sensor.house_average": -0.5},
        "humidity_sensors": ["sensor.house_humidity"],
        "humidity_offsets": {"sensor.house_humidity": -2.0},
        "home_presence_entities": ["person.household"],
        "occupancy_entities": ["binary_sensor.downstairs"],
        "media_player_entities": ["media_player.lounge"],
    }

    assert coordinator._whole_house_average_settings(settings) == settings["whole_house_average"]


def test_shared_house_average_migrates_legacy_plant_settings(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)

    average = coordinator._whole_house_average_settings(_settings())

    assert average["temperature_sensors"] == ["sensor.living_temperature"]
    assert average["temperature_offsets"] == {"sensor.living_temperature": -1.0}
    assert average["home_presence_entities"] == ["person.isaac"]
    assert average["occupancy_entities"] == ["binary_sensor.downstairs_presence"]


def test_hot_room_reader_uses_fresh_reports_and_canonical_offsets(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    now = dt_util.utcnow()
    states = {
        "sensor.hot": State("sensor.hot", "28", {"unit_of_measurement": "°C"}, last_reported=now),
        "sensor.stale": State(
            "sensor.stale", "35", {"unit_of_measurement": "°C"}, last_reported=now - timedelta(minutes=20)
        ),
        "sensor.missing": State("sensor.missing", "unavailable", last_reported=now),
        "sensor.fahrenheit": State("sensor.fahrenheit", "80.6", {"unit_of_measurement": "°F"}, last_reported=now),
    }
    hass.states.get = states.get
    raw = {"hot_room_boost_enabled": True, "hot_room_temperature_sensors": list(states)}
    value, entity_id = coordinator._read_hot_room_temperature(raw, {"temperature_offsets": {"sensor.hot": -0.5}})
    assert value == 27.5
    assert entity_id == "sensor.hot"
    assert coordinator._read_hot_room_temperature({**raw, "hot_room_boost_enabled": False}, {}) == (None, None)
    assert coordinator._read_hot_room_temperature(
        {**raw, "hot_room_temperature_sensors": ["sensor.stale", "sensor.missing", "sensor.absent"]}, {}
    ) == (None, None)


@pytest.mark.asyncio
async def test_plant_commands_evaporative_cooling(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    await coordinator._async_control_whole_house_plant({}, _settings(fresh_air_max_outdoor_temperature=20.0))

    hass.services.async_call.assert_has_awaits(
        [
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": "climate.magiqtouch_zone_1", "hvac_mode": "cool"},
                blocking=True,
                context=ANY,
            ),
            call(
                "climate",
                "set_fan_mode",
                {"entity_id": "climate.magiqtouch_zone_1", "fan_mode": "8"},
                blocking=True,
                context=ANY,
            ),
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": "climate.magiqtouch_zone_1", "hvac_mode": "cool"},
                blocking=True,
                context=ANY,
            ),
        ]
    )
    assert coordinator._whole_house_plant_live["current_temperature"] == 27.0
    assert coordinator._whole_house_plant_live["mode"] == "off"
    assert coordinator._whole_house_plant_live["requested_mode"] == "cool"
    assert coordinator._whole_house_plant_live["command_pending"] is True
    assert coordinator._whole_house_plant_live["fan_speed"] is None
    assert coordinator._whole_house_plant_live["requested_fan_speed"] == 8


@pytest.mark.asyncio
async def test_plant_retries_until_entity_reports_requested_mode(hass, mock_config_entry):
    """A missed first command must not leave RoomMind believing cooling is active."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    settings = _settings(fresh_air_max_outdoor_temperature=20.0)
    await coordinator._async_control_whole_house_plant({}, settings)
    await coordinator._async_control_whole_house_plant({}, settings)

    cool_calls = [
        item
        for item in hass.services.async_call.await_args_list
        if item.args[:2] == ("climate", "set_hvac_mode") and item.args[2].get("hvac_mode") == "cool"
    ]
    # Initial mode command, post-fan confirmation, then the next-cycle retry.
    assert len(cool_calls) == 3


@pytest.mark.asyncio
async def test_plant_mode_command_is_not_blocked_by_fan_command_failure(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get

    async def service_call(domain, service, data, **kwargs):
        if service == "set_fan_mode":
            raise TimeoutError("slow controller")

    hass.services.async_call = AsyncMock(side_effect=service_call)

    await coordinator._async_control_whole_house_plant({}, _settings(fresh_air_max_outdoor_temperature=20.0))

    assert hass.services.async_call.await_args_list[0].args[:3] == (
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.magiqtouch_zone_1", "hvac_mode": "cool"},
    )

    await coordinator._async_control_whole_house_plant({}, _settings(fresh_air_max_outdoor_temperature=20.0))
    fan_calls = [
        item for item in hass.services.async_call.await_args_list if item.args[:2] == ("climate", "set_fan_mode")
    ]
    assert len(fan_calls) == 2
    assert coordinator._whole_house_plant_manager.state.commanded_fan_speed is None


@pytest.mark.asyncio
async def test_plant_reports_controller_mode_while_cooling_command_is_pending(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "fan_only", {"fan_mode": "5"}),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    await coordinator._async_control_whole_house_plant({}, _settings(fresh_air_max_outdoor_temperature=20.0))

    live = coordinator._whole_house_plant_live
    assert live["mode"] == "fan_only"
    assert live["requested_mode"] == "cool"
    assert live["command_pending"] is True
    assert live["fan_speed"] == 5
    assert live["requested_fan_speed"] == 8
    assert "waiting for controller (fan only)" in live["reason"]


def test_whole_house_override_expires(hass, mock_config_entry, monkeypatch):
    coordinator = _create_coordinator(hass, mock_config_entry)
    monkeypatch.setattr("custom_components.roommind_eklabs.coordinator.time.time", lambda: 1000.0)

    active = coordinator._active_whole_house_override(
        {"whole_house_override": {"mode": "cool", "temperature": 23, "until": 4600}}
    )
    expired = coordinator._active_whole_house_override(
        {"whole_house_override": {"mode": "heat", "temperature": 20, "until": 999}}
    )

    assert active == {"mode": "cool", "temperature": 23.0, "until": 4600.0}
    assert expired is None


@pytest.mark.asyncio
async def test_plant_averages_corrected_humidity_sensors(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    settings = _settings()
    settings["whole_house_average"] = {
        "temperature_sensors": ["sensor.living_temperature"],
        "temperature_offsets": {},
        "humidity_sensors": ["sensor.living_humidity", "sensor.office_humidity"],
        "humidity_offsets": {"sensor.office_humidity": -10.0},
        "home_presence_entities": ["person.isaac"],
        "occupancy_entities": ["binary_sensor.downstairs_presence"],
        "media_player_entities": [],
    }
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "sensor.living_humidity": State("sensor.living_humidity", "50"),
        "sensor.office_humidity": State("sensor.office_humidity", "60"),
        "person.isaac": State("person.isaac", "home"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    await coordinator._async_control_whole_house_plant({}, settings)

    assert coordinator._whole_house_plant_live["current_humidity"] == 50.0
    assert coordinator._whole_house_plant_live["entity_id"] == "climate.magiqtouch_zone_1"
    assert hass.services.async_call.await_args_list
    assert all(
        item.args[2]["entity_id"] == "climate.magiqtouch_zone_1" for item in hass.services.async_call.await_args_list
    )


@pytest.mark.asyncio
async def test_plant_uses_fan_only_for_fresh_air(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 16.0
    coordinator.outdoor_humidity = 40.0
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "22", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
        "input_boolean.fresh_air": State("input_boolean.fresh_air", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    await coordinator._async_control_whole_house_plant(
        {}, _settings(ventilation_request_entities=["input_boolean.fresh_air"])
    )

    calls = hass.services.async_call.await_args_list
    assert calls[-1].args[:3] == (
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.magiqtouch_zone_1", "hvac_mode": "fan_only"},
    )


@pytest.mark.asyncio
async def test_active_gas_heat_interlocks_cooling(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    coordinator.outdoor_temp_effective = 22.0
    coordinator.outdoor_humidity = 40.0
    coordinator._shared_heat_plans = [{"active": True}]
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    states = {
        "climate.magiqtouch_zone_1": State("climate.magiqtouch_zone_1", "off"),
        "sensor.living_temperature": State("sensor.living_temperature", "28", {"unit_of_measurement": "°C"}),
        "person.isaac": State("person.isaac", "home"),
        "binary_sensor.downstairs_presence": State("binary_sensor.downstairs_presence", "on"),
    }
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()

    await coordinator._async_control_whole_house_plant({}, _settings())

    hass.services.async_call.assert_not_awaited()
    assert coordinator._whole_house_plant_live["mode"] == "off"
    assert coordinator._whole_house_plant_live["reason"] == "heating interlock"
