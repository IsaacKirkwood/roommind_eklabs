"""Real-time fan pacing, acknowledgement and safe shutdown regressions."""

from custom_components.roommind_eklabs.managers.fan_ramp import FanRamp


def evaluate(ramp, now=0, **changes):
    values = dict(
        target_mode="cool",
        target_speed=10,
        previous_mode="cool",
        reported_mode="cool",
        reported_speed=4,
        feedback_live=True,
        minimum_speed=4,
        step_minutes=3,
        allow_shutdown_taper=False,
        now=now,
    )
    values.update(changes)
    return ramp.evaluate(**values)


def test_cold_start_uses_minimum_then_reaches_ten_in_eighteen_minutes():
    ramp = FanRamp()
    plan = evaluate(ramp, reported_mode="off", reported_speed=None)
    assert plan.speed == 4 and plan.ramping
    ramp.command_accepted(4, 0)
    evaluate(ramp, 0)
    assert evaluate(ramp, 179).speed == 4
    for speed in range(5, 11):
        at = (speed - 4) * 180
        plan = evaluate(ramp, at, reported_speed=speed - 1)
        assert plan.speed == speed
        ramp.command_accepted(speed, at)
        evaluate(ramp, at, reported_speed=speed)
    assert not evaluate(ramp, 1080, reported_speed=10).ramping


def test_slow_response_pauses_and_allows_a_minute_after_confirmation():
    ramp = FanRamp()
    ramp.command_accepted(4, 0)
    assert evaluate(ramp, 500, feedback_live=False).speed == 4
    assert evaluate(ramp, 500).speed == 4
    assert evaluate(ramp, 559).speed == 4
    assert evaluate(ramp, 560).speed == 5


def test_unconfirmed_or_failed_steps_never_advance():
    ramp = FanRamp()
    evaluate(ramp, 0)
    assert evaluate(ramp, 180).speed == 5
    # No HA acceptance: it may retry 5, but never jump to 6.
    assert evaluate(ramp, 500).speed == 5
    ramp.command_accepted(5, 500)
    assert evaluate(ramp, 1000, reported_speed=4).speed == 5
    assert evaluate(ramp, 1000, reported_speed=4).waiting


def test_no_catch_up_burst_after_long_poll_gap():
    ramp = FanRamp()
    evaluate(ramp, 0)
    assert evaluate(ramp, 5000).speed == 5


def test_downward_target_and_reversal_still_move_one_level():
    ramp = FanRamp()
    evaluate(ramp, 0, reported_speed=10, target_speed=4)
    assert evaluate(ramp, 180, reported_speed=10, target_speed=4).speed == 9
    ramp.command_accepted(9, 180)
    evaluate(ramp, 180, reported_speed=9, target_speed=10)
    assert evaluate(ramp, 359, reported_speed=9, target_speed=10).speed == 9
    assert evaluate(ramp, 360, reported_speed=9, target_speed=10).speed == 10


def test_normal_shutdown_tapers_to_minimum_then_powers_off():
    ramp = FanRamp()
    stop = dict(target_mode="off", target_speed=None, allow_shutdown_taper=True)
    assert evaluate(ramp, 0, reported_speed=10, **stop).speed == 10
    for index, speed in enumerate(range(9, 3, -1), start=1):
        at = index * 180
        plan = evaluate(ramp, at, reported_speed=speed + 1, **stop)
        assert plan.speed == speed and plan.stopping and plan.mode == "cool"
        ramp.command_accepted(speed, at)
        evaluate(ramp, at, reported_speed=speed, **stop)
    assert evaluate(ramp, 1260, reported_speed=4, **stop).mode == "off"


def test_safety_or_manual_off_bypasses_taper_immediately():
    ramp = FanRamp()
    evaluate(ramp, 0, reported_speed=10)
    plan = evaluate(ramp, 1, target_mode="off", target_speed=None)
    assert plan.mode == "off" and plan.speed is None
    assert ramp.requested is None


def test_restart_adopts_existing_running_fan_without_jumping():
    ramp = FanRamp()
    assert evaluate(ramp, 0, reported_speed=6).speed == 6
    assert evaluate(ramp, 179, reported_speed=6).speed == 6
    assert evaluate(ramp, 180, reported_speed=6).speed == 7


def test_manual_fan_change_is_adopted_as_new_starting_point():
    ramp = FanRamp()
    evaluate(ramp, 0, reported_speed=6)
    assert evaluate(ramp, 180, reported_speed=8).speed == 8
    assert evaluate(ramp, 359, reported_speed=8).speed == 8
    assert evaluate(ramp, 360, reported_speed=8).speed == 9


def test_confirmed_physical_stop_starts_next_run_at_minimum():
    ramp = FanRamp()
    evaluate(ramp, 0, reported_speed=10)
    assert evaluate(ramp, 200, reported_mode="off", reported_speed=None).speed == 4


def test_zero_interval_disables_ramp():
    ramp = FanRamp()
    assert evaluate(ramp, step_minutes=0).speed == 10
