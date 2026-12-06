# RoomMind comfort, learning and efficiency audit

Date: 6 December 2026, Australia/Melbourne. Releases: RoomMind 0.8.30 and
Magiqtouch HA integration 1.1.9. No ESP32 firmware change.

## Scope and evidence

Reviewed sensor ingestion, calibration, shared averages, weather, schedules,
room and central control, model training, MPC optimisation, mode feedback,
command retries, protection gates, persistence, history and the frontend build.
Verified with the actual HA 2026.11.3 libraries in an isolated temporary test
directory, plus live board status and HA diagnostics. The initial full suite
had 2,279 passes and eight failures. Several failures were stale test fixtures;
the shared heat averaging and house prediction exception paths were real bugs.

## Findings fixed

| Finding | Result |
|---|---|
| Cached or pending controller mode could train as delivered cooling | Exclude reconnecting, queued, expired/rejected and unhealthy-link feedback. Bridge exposes physical preparation and cooling status. |
| Requested Cool included pad preparation | Exclude preparation and explicitly inactive cooling from learning; show preparation separately on the house card. |
| A thermostat in Heat mode was assumed to be firing | Use reported HVAC action; skip ambiguous heating observations. |
| Central fan/water cooling contaminated room idle learning | Pause affected room learning while central air operation is active or uncertain. Preserve parameters and follow measured temperature. |
| Every update assumed thirty seconds, even after slow requests | Measure elapsed time. Rebase on startup and gaps over three minutes; discard mixed or unobserved intervals. |
| Changed averages or offsets looked like sudden building heat gain/loss | Track contributing house sensors and offsets; rebase the house model when that set changes. Exclude house readings older than fifteen minutes using last report, including unchanged reports. |
| Solar, outdoor temperature, residual heat and occupancy used only the last value in a training batch | Time-average these inputs alongside fan power and shared heat. |
| Energy cost treated C=1 learned rates as watts; analytical power ignored capacitance | Use relative actuator effort for the preference and consistent RC units for proportional power. Equivalent models in different units now make equivalent decisions. |
| House idle forecast omitted sunlight; history assumed full fan | Include current solar input and fan-weighted cooling. |
| A bad house prediction could abort the coordinator | Fall back to ordinary temperature control when prediction fails. |
| Humidity restart margin applied even without hitting the limit | Latch humidity lockout only at the limit and release at the configured restart margin. Missing indoor humidity blocks water cooling. |
| Minimum fan runs could import unsuitable air or cool below their floor | Automatic fan cooling yields to deteriorating conditions and its indoor floor. Explicit ventilation retains its separate behaviour. |
| RoomMind could cancel cooling before the bridge's ten-minute retry ended | Pending transport/reconnection takes priority over the short mismatch timer. Unavailability and safety interlocks still stop operation. |
| Configured AQI sensor failure bypassed its gate | Missing AQI feedback blocks the configured air-quality gate. |
| Generic runtime fault immediately restarted on the next poll | Latch the fault; select Off and then the desired mode to reset. This remains separate from the removed timed evaporative rest policy. |
| Weather service called every control tick and malformed values could poison predictions | Ten-minute cache, ten-second call timeout, one-minute failure backoff, bounded last-good forecast and finite numeric validation. |
| Malformed sensor/setpoint attributes and legacy shared heat offsets | Ignore nonfinite sensor/weather values, tolerate malformed idle setpoints and retain source-specific averaging when canonical inputs are absent. |

## Validation

The full regression suite covers room actuation, learning, schedules, presence,
windows, covers, coils, compressor groups, storage and WebSocket settings. New
regressions exercise the findings above. The bridge suite also tests real HTTP
acceptance versus later status confirmation and ownership fallback. TypeScript
compilation, both production bundles, backend lint and frontend lint are checked.
Final result: **2,314 RoomMind tests and all 11 bridge tests passed**. Frontend
lint retains four existing console warnings, with no errors.

## Deployment verification

Both integrations were backed up and deployed, and HA was restarted once.
The board reported physical cooling active, operating state 22, healthy HVAC
link and fan 10. HA independently reported connected, confirmed, no pending
commands, status age zero and the same physical cooling/fan feedback.

The UI saved and retained the 25°C target, 60% indoor humidity limit, 5-point
humidity restart margin and enabled upstairs boost. Automatic fresh-air cooling
now requires cooler outdoor air. The generic runtime safety limit was extended
from four to twelve hours to avoid stopping a legitimate hot-day cooling run.
These are live installation settings, not new global defaults.

Testing does not measure household kWh or prove long-term model accuracy. Existing
learned parameters and counters are retained; clean new observations allow them
to adapt rather than discarding all learning.

## Remaining limits and operating choices

- The central plant has one zone. A hot upstairs room and a cold downstairs room
  cannot receive independent airflows through software alone. Boost respects the
  house-average floor, but that is not a guarantee for the coldest room.
- A single thermal model cannot identify actual electrical power, fan efficiency,
  pump consumption, tariffs or heat-pump COP from temperatures alone. Electrical
  metering is needed to quantify savings or optimise an actual power bill.
- Evaporative effectiveness varies with outdoor temperature, humidity, exhaust
  openings and pad condition. Wet-bulb advantage is a suitability check, not a
  measured supply-air temperature or guaranteed cooling capacity.
- House humidity is an average. A damp room can exceed the average; configure
  representative sensors and keep exhaust paths open. Room mould protection is
  separate from this central humidity gate.
- The operating forecast holds humidity and the upstairs temperature excess
  approximately constant. It is advisory, not an independently trained upstairs
  or moisture model.
- Firmware ownership fallback and the bridge's ten-minute retry remain intact.
  Software cannot eliminate radio outages; cached state is explicitly excluded
  from learning and labelled as waiting in the house card.
- The generic continuous-runtime limit still needs to suit the length of a hot
  day. It is a manual-reset safety stop, not an energy-saving rest schedule.
- HA 2026.11 logs temperature-API deprecations for both climate integrations.
  The current APIs still work, but both need a compatibility migration before
  HA 2027.11 removes them. This release retains the fork's older-HA support.
- The existing HomeKit bridge references `climate.roommind_isaac_bedroom_override`
  and fails to start because that entity is absent. The EKLabs fork uses a
  different entity namespace. This is separate HA/HomeKit configuration debt;
  it does not prevent the central cooler or RoomMind panel from operating.
  HomeKit pairing/filter changes were not made as part of the cooling audit.

Post-restart logs showed startup schedule-service fallback warnings, followed
by normal control. Unrelated HA template, cloud DNS, MQTT discovery and HomeKit
errors were also present; no new RoomMind/controller exception was found in the
deployment check. These unrelated errors are not evidence of an ESP32 outage.

Keep the 25°C target, 60% indoor humidity cap and upstairs boost as the comfort
baseline. Prefer genuinely cooler outside air and stop unnecessary automatic fan
operation. Do not reduce fan speed blindly while upstairs remains above target,
and do not deliberately heat/cool the house merely to generate training samples.
