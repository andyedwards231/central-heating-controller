# Central Heating Controller

A Home Assistant integration that runs one thermostat around the times you want
to be warm. It learns how your house heats up and cools down, starts early enough
to be warm on time, and shows the next 24 hours on its own **Heating** screen.

It does not replace frost protection or manufacturer safety systems. Keep the
thermostat, boiler and valves set up as their makers advise.

## Installation

Needs Home Assistant 2026.9.3 or newer.

1. Copy `custom_components/central_heating_controller` into `<config>/custom_components/`.
2. Restart Home Assistant.
3. Open Settings → Devices & services → Add integration.
4. Search for Central Heating Controller.
5. Choose the thermostat, people and temperatures.

**Heating** then appears in the sidebar. There is no dashboard or card to add.

With HACS, add `https://github.com/andyedwards231/central-heating-controller` as a
custom repository of type **Integration** instead of step 1.

### Upgrading from 1.x

Copy the folder over the old one and restart. Your settings, comfort times and
gas learning are kept, and the last days of Home Assistant history are used to
learn how the house heats, so it does not start from nothing.

- Comfort times now control the heating directly. The Home Assistant schedule
  helper is no longer used and can be deleted.
- If you never entered comfort times, the default ones apply. Check them on the
  Heating screen.
- Outside comfort times the house is kept at the daytime temperature, and at the
  night temperature between the night hours.
- The old Heating dashboard and its card no longer work. Remove that dashboard.
  The [kiosk chart](docs/kiosk-card.md) is still available.
- Automations that call `central_heating_controller.set_smart_schedule` need to
  use `central_heating_controller.set_comfort_times`.

## The Heating screen

- **Now**: inside, target and outside temperatures, and a chart of the next 24
  hours with likely heating shaded. **List** shows the same as times. Below are
  today's gas cost and boiler time against yesterday, and the last seven days.
  The arrows above the chart go back a day at a time, up to seven days, to see
  when the boiler ran, for how long, and why. Tapping a day below does the same.
- **Rooms**: the temperature and humidity in each room, with the last 24 hours.
  Tap a room for a larger chart, the last 7 days, and its low, average and high.
- **Comfort times**: drag a block to move it, or its ends to change the start or
  end. **+** adds a time. Copy a day to the weekdays or the whole week.
- **Learning**: what has been learned, what is left, and yesterday's real
  temperature against the forecast.

Auto, Away, Off and **Boost** are at the top of every page.

**Boiler time** comes from the heating signal chosen in the settings. An on/off
signal is counted as it is. A signal in percent is read as the share of time the
boiler runs, so an hour at 25% counts as 15 minutes; that is an estimate, not a
reading from the boiler. Past days come from Home Assistant's own history, which
it normally keeps for ten days.

## Setup

Change any of these later with **Configure** on the integration.

| Setting | What it is |
| --- | --- |
| `climate_entity` | The thermostat to control. One controller per thermostat. |
| `person_entities` | The people who count as someone being home. |
| `home_zone_entity` | The zone that is home. |
| `destination_entity` | A sensor with the current destination, for warming up before you arrive. |
| `arrival_time_entity` | Optional arrival time for that journey. |
| `weather_entity` | Hourly weather forecast. Needed for the 24-hour chart and early start. |
| `outdoor_temperature_entity` | Outdoor temperature sensor. Needed for the same. |
| `heating_activity_entity` | Heating demand in %, or an on/off sensor. Without it the thermostat's own heating state is used. |
| `gas_rate_entity`, `gas_consumption_entity`, `gas_previous_consumption_entity` | Gas price in GBP/kWh and half-hourly gas use, for costs. |
| `active_hvac_mode` | The thermostat's mode when heating, such as `heat`. |
| `high_temperature` | Comfort temperature, during comfort times. |
| `low_temperature` | Daytime temperature, in between. |
| `eco_temperature` | Away temperature, when nobody is home. |
| `smart_night_start`, `smart_night_end`, `smart_night_temperature` | Night hours and temperature. |
| `fallback_warmup_minutes`, `maximum_warmup_minutes` | Warm-up time before you arrive home until it is learned, and the longest allowed. |
| `destination_home_value` | Another destination name that means home. |

### Comfort times

Days without comfort times of their own use these:

| | Morning | Evening |
| --- | --- | --- |
| Monday to Friday | 07:00–09:00 | 17:00–22:00 |
| Saturday and Sunday | 08:00–11:00 | 16:00–22:30 |

A day you have emptied stays empty. Night is 23:00–07:00 at 16° unless changed; an
upgrade that never had a night temperature keeps the daytime one. A comfort time
inside the night wins.

## Boost

Boost heats for 30 minutes, 1 hour or 2 hours, to one degree above the comfort
temperature, or above the room if that is already warmer. It works in any mode,
Off included, and goes back to that mode afterwards.

## Learning and early start

Six things have to be right before heating starts early by itself:

1. 40 stretches of warming up and cooling down
2. How long the boiler takes to be felt
3. How much heat it takes to hold a temperature
4. to 6. Forecasts 1, 6 and 24 hours ahead that turn out close to the real temperature

Once all six have held for an hour, **Start early to be warm on time** begins to
work. Turn it off on the Learning page at any time. Until then, and whenever it
is off, heating starts at the comfort time itself.

After an installation or upgrade, up to ten days of recorded thermostat, outdoor
and demand history are used, so this can be done within an hour or two. With no
history it takes a few days of normal heating.

Forecasts are checked against the thermostat setting and weather that really
happened. Going out, a boost or a change by hand does not count as a mistake.

If a sensor stops, heating carries on at the set comfort times until it is back.

After changing the boiler, radiators or insulation, tick **Forget everything
learned and start again** in Configure (`reset_learning`).

## Gas costs

Costs are for heating only, at the current unit rate, with no standing charge. A
combi boiler also heats water, so the integration compares half-hourly gas use
with heating demand and charges only the part that follows the heating. It is an
estimate: hot water used while the heating is on can blur it.

It needs 30 complete half hours over three days, with some heating and some not.
Those are taken from the last 10 days of Home Assistant's history, so the cost is
usually known soon after setting it up. If not, the Heating screen says why.

With the Octopus Energy integration, choose **Current Accumulative Consumption
Gas** for today and **Previous Accumulative Consumption (kWh) Gas** for the day
before.
Costs never affect whether or when heating runs.

## Setting the thermostat by hand

If the thermostat is changed by hand or by another app, the controller leaves it
alone and the Heating screen says **Set by hand**. It takes over again when:

- you press **Resume**, choose a mode or start a boost
- the target would change anyway, such as at the next comfort time or when someone
  comes or goes
- you change a temperature

## Coming and going

When nobody is home the house is kept at the away temperature. **Away** does the
same until someone who was out comes back, or a journey home starts.

If the destination means home, heating starts so the house is warm on arrival. A
destination matches if it is the home zone's name or ID, or `destination_home_value`;
capitals, spaces, hyphens and underscores do not matter. With an arrival time set
up, a missing, past or unreadable time means no heating for that journey.

## Entities and actions

A typical installation has these, for automations and other dashboards:

- `select.central_heating_controller_controller_mode`
- `button.central_heating_controller_heat_blast` (a one-hour boost)
- `switch.central_heating_controller_smart_heating_control` (early start)
- `switch.central_heating_controller_auto_mode`
- `sensor.central_heating_controller_status`
- `sensor.central_heating_controller_effective_target_temperature`
- `sensor.central_heating_controller_indoor_temperature_forecast`
- `sensor.central_heating_controller_smart_heating_plan`
- `sensor.central_heating_controller_smart_heating_readiness`
- `sensor.central_heating_controller_learned_heating_rate`
- `sensor.central_heating_controller_preheat_start_time`
- `sensor.central_heating_controller_predicted_heating_cost_today` and `_tomorrow`
- `number.central_heating_controller_high_temperature`, `_low_temperature`,
  `_eco_temperature`, `_fallback_warmup_minutes` and `_maximum_warmup_minutes`

The status sensor is one of:

| State | Meaning |
| --- | --- |
| `high` | Comfort temperature |
| `low` | Daytime or night temperature |
| `pre_heating` | Warming up before someone arrives |
| `away` | Nobody home |
| `off` | Heating off |
| `heat_blast` | Boost |
| `manual_override` | Set by hand |
| `unavailable` | The thermostat is not responding |

Actions: `central_heating_controller.boost`, `central_heating_controller.stop_boost`
and `central_heating_controller.set_comfort_times`.

```yaml
action: central_heating_controller.set_comfort_times
data:
  weekly_schedule:
    monday:
      - start: "06:30"
        end: "08:00"
```

## Rooms

On **Settings → Devices & services → Central Heating Controller**, press **Add
room**. Give it a name and choose a temperature sensor or thermostat, a humidity
sensor, or both. Each room can be edited or deleted on the same page.

Rooms are for looking at only: they never change when the heating comes on.

## Tado X

Use the thermostat's `climate.*` entity from the **Matter** integration with the
mode `heat`. The Tado integration does not support Tado X. Changes made by a Tado
schedule or the Tado app count as set by hand.

## Troubleshooting

- **Nothing on the chart**: choose a weather forecast and an outdoor sensor in
  Configure.
- **Learning is stuck**: the Learning page says what it is waiting for.
- **Heating does not start before you arrive**: check the destination, home zone
  and arrival time.
- **Repairs** lists any chosen entity that has gone missing.
- **Logs**: look for `custom_components.central_heating_controller`.
- **Diagnostics**: download from the integration. Locations and journeys are
  left out.

## Removal

1. Choose Off first if you want the thermostat left off.
2. Delete the integration in Settings → Devices & services.
3. Check the thermostat is under your normal control.
4. Delete `<config>/custom_components/central_heating_controller` and restart.

## Development

With Python 3.14, uv and Node:

```bash
uv sync --frozen
uv run pytest
uv run ruff check .
node --test tests/js/*.test.mjs
```

The Heating screen is one file with no build step,
`custom_components/central_heating_controller/frontend/panel.js`. Its font is
[Figtree](https://github.com/erikdkennedy/figtree), under the SIL Open Font License.
