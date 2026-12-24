# Changelog

## 2.2.1 — 2026-12-24

- Fixed the gas cost staying on "Needs a few more days of gas readings". Readings
  converted from cubic metres, which is what most UK meters count, were thrown
  away as estimates.
- Gas cost is now learnt from the readings Home Assistant already has, instead of
  only from new ones.
- When the cost still isn't known, the screen says what is missing.

## 2.2.0 — 2026-12-23

A **Rooms** page on the Heating screen, with the temperature and humidity around
the house. Add rooms with **Add room** on the integration's page.

- Every room now, with its last 24 hours and its low and high.
- The warmest and coolest room, and the average.
- Tap a room for the last 24 hours or 7 days, with low, average and high.

Rooms are only shown. They never affect the heating, and adding or changing one
does not restart the controller.

## 2.1.0 — 2026-12-23

Look back over the last seven days. Arrows above the chart step a day at a time,
and tapping a day in **Last 7 days** opens it.

- When the boiler ran, for how long and what it cost.
- Why: a comfort time, a boost, set by hand, nobody home and so on, and who was
  thought to be home at the time.
- Real inside, outside and target temperatures.

Fixed: time on counted gentle heating as fully on. With a thermostat that reports
heating in percent, an hour at 25% is now 15 minutes of the boiler running, not an
hour. Days already recorded are corrected as well. Costs were always worked out
this way and do not change.

The next 24 hours no longer lists heating that has already finished today.

## 2.0.0 — 2026-12-23

A new **Heating** screen, for phones and laptops. It appears in the sidebar by
itself, with no dashboard or card to install.

- The next 24 hours: inside, outside and target temperatures with likely heating
  shaded, as a chart or a list of times.
- Gas cost and heating time so far, for the whole of today, and yesterday, plus
  the last seven days.
- Boost for 30 minutes, 1 hour or 2 hours at one degree warmer, in any mode.
- Comfort times you drag, for each day of the week.
- What has been learned and what is left.

Comfort times now control the heating. **The Home Assistant schedule helper is no
longer used.** Without comfort times of your own, default ones apply.

Learning could get stuck for good in 1.x, and no longer does:

- Going out, boosting or changing the thermostat by hand was counted as a wrong
  forecast. Forecasts are now checked against what the thermostat was really asked
  to do and the weather that really happened.
- Thermostats and sensors that only report changes were treated as silent.
- Up to ten days of recorded history are used after an upgrade.

Early start now switches on by itself once learning is done, and can be turned off
at any time.

Also fixed: the status sensor could miss an update when the target changed twice
in quick succession.

Upgrading: settings, comfort times and gas learning are kept. Delete the old
Heating dashboard. `set_smart_schedule` is replaced by `set_comfort_times`. The
kiosk chart still works; its file is much smaller.

## 1.9.1 — 2026-11-27

Normal starts and ends in the Home Assistant schedule now preserve time already
spent passing the automatic timing checks. Editing the weekly timetable or
losing the schedule still restarts the one-hour check.

When every candidate plan falls below a required temperature, the planner
compares the size and duration of the shortfalls before optimising energy use.
This helps it favour plans that recover sooner when the room is already cold.
The Comfort times preview and Learning dashboard show which temperature
requirement the selected plan misses and when.

Update through HACS and restart Home Assistant. Copy the attached dashboard
JavaScript and change the resource URL to
`/local/central-heating-controller-card.js?v=1.9.1`.

Validated with 519 Python tests, 72 JavaScript tests and Ruff.

## 1.9.0 — 2026-10-30

Separates optional gas cost learning from automatic heating readiness. Unstable
gas calibration, unavailable rates or meters, and cost-estimation failures leave
cost estimates unknown without preventing temperature control. Temperature-model
evidence, forecast accuracy, fresh inputs, feasible plans, an hour of continuous
safety checks, explicit opt-in and thermostat command/target guards remain.
The Learning dashboard gives optional gas learning its own collapsed section.

Arrival warm-up now simulates the newer thermal model's demand, heat loss and
response behaviour. Missing or stale inputs and incomplete learning use the
configured fallback duration; the configured maximum remains a hard cap. The
retired binary rate learner is removed from active control. Its saved values
remain in diagnostics, and the existing rate entity now reports **Learned heat
gain** at full demand, before heat loss.

Existing thermal samples, forecast errors, gas observations, settings, comfort
times and opt-in state are retained. Storage versions and learning-source keys
are unchanged; no reset or migration is needed. Installation keeps automatic
timing off unless it was explicitly enabled before.

Update the integration through HACS when ready, then restart Home Assistant.
For the separate dashboard changes, copy the attached JavaScript and update its
resource URL to `/local/central-heating-controller-card.js?v=1.9.0`.

Validated with 512 Python tests, 71 JavaScript tests, Ruff, and a browser check
of ready heating alongside unavailable optional costs using simulated data.

## 1.8.1 — 2026-10-24

Keeps the first and final time labels inside the chart on narrow screens and
fits the larger temperature buttons into their grid without overlap. Includes
the simplified Now, Comfort times and Learning dashboard from v1.8.0. Use the
attached JavaScript with `/local/central-heating-controller-card.js?v=1.8.1`.

Validated with the same 537 Python and 69 JavaScript tests and a 390px phone check.

## 1.8.0 — 2026-10-24

Simplifies the Heating dashboard into **Now**, **Comfort times** and **Learning**.
Now puts the indoor temperature, current target and 24-hour graph first, names
what currently controls heating, and summarises the next predicted heating period
and target change. Estimated heating is shaded. Past temperatures opens the
thermostat's Home Assistant history; costs are in a collapsed section.

Comfort times explicitly offers **Use my existing schedule** or **Set comfort
times here**, displays the inherited weekly timetable, and explains that users
choose when warmth is wanted while automatic timing learns when to start heating.
The future plan is behind a preview disclosure, and saved custom times never
silently enable live control. Night settings and daytime allowance are collapsed.

Learning shows a short, plain-language list of remaining needs and measured
forecast errors. Full diagnostics remain available under detailed checks. Opt-in
moves here as **Enable automatic timing**, retaining all backend safety checks
and requiring Auto with no temporary override. New drafts made while saving are
preserved, service errors stay inline, and repeated clock-change hours include
their time zone. A near-threshold coverage score no longer rounds to a misleading
passing value.

The backend adds the configured thermostat, schedule and validated activity
metadata plus a sanitised cached timetable for display. Heating policy, learning
history and the kiosk card's rendering behaviour are preserved.

Update through HACS and restart Home Assistant for the timetable/history metadata.
Replace the dashboard JavaScript with the attached file and update the resource
URL to `/local/central-heating-controller-card.js?v=1.8.0`. The attached `heating.yaml`
renames the three tabs; existing mode names and URL paths remain compatible.
Automatic timing remains off unless explicitly enabled after readiness.

Validated with 537 Python tests, 69 JavaScript tests and desktop/phone browser
checks, including keyboard period editing and simulated save failures.

## 1.7.1 — 2026-10-24

Fixes temperature and schedule edits briefly making the dashboard unavailable.
Validated settings now update the running controller directly, preserving its
entities, learned models and cached weather data while recalculating the plan.
Changes to configured source entities still reload the integration as before.

Temperature controls offer 0.5°C steps when the thermostat does not specify its
own increment. An explicitly advertised thermostat increment is still honoured.
The dashboard disables controls while saving and shows an inline message if a
setting cannot be saved.

Update through HACS and restart Home Assistant. Replace the dashboard JavaScript
with the attached file and change the existing resource URL to
`/local/central-heating-controller-card.js?v=1.7.1`, then refresh. Existing dashboard
and kiosk YAML remain valid. Intelligent heating remains opt-in.

Validated with 534 Python tests and 66 JavaScript tests.

## 1.7.0 — 2026-10-23

Adds a readiness indicator and explicit opt-in intelligent heating control. The
update starts in preview and keeps the existing schedule in control. Overview
shows which policy is running; Schedule and Learning explain the remaining
learning, accuracy, input, gas-calibration and comfort checks.

Live control requires recent measured forecast accuracy at 1, 6 and 24 hours,
learnt thermal/demand response, a feasible plan and an hour of continuously
passing checks. The enable action is rejected before readiness; it never arms
a controller to activate for the first time automatically.

After opting in, unsafe or stale inputs, invalid targets, calculation failures
and thermostat command failures restore the existing schedule. Off, Away, Heat
Blast and manual overrides retain priority, including changes arriving during
planning or a thermostat command. Return to existing schedule removes consent;
learning resets also disarm it. Forecasts and accuracy scoring follow the policy
actually selected for live control. Gas estimates remain statistical and savings
are not guaranteed.

Update via HACS and restart Home Assistant. Replace the dashboard JavaScript
with the attached file and update the existing resource URL to
`/local/central-heating-controller-card.js?v=1.7.0`, then refresh. Existing dashboard
and kiosk YAML remain valid.

Validated with 532 Python tests, 62 JavaScript tests and desktop/phone browser checks.

## 1.6.0 — 2026-10-23

## Dedicated Heating dashboard

Adds a ready-to-use dashboard with three views:

- **Overview:** current and target temperature, live Auto/Away/Off controls, the next 24 hours with expected heating shaded, estimated heating costs and known arrival timing.
- **Schedule:** the proposed temperature forecast, editable comfort periods, configurable night settings and maximum daytime drop. Clearly marked **Preview only**. Changing the comfort temperature also changes the existing live High setting; schedule edits affect the preview only.
- **Learning:** measured forecast errors at 1, 6 and 24 hours, sample counts, heating response and matched gas readings. Missing data is shown explicitly.

The kiosk card remains supported and its rendering path is unchanged. The dashboard adapts to phone and desktop layouts, retains schedule drafts through sensor updates and ignores unrelated entity updates.

## Install

Update the integration through HACS and restart Home Assistant if upgrading from before v1.5.0. This release does not change the heating policy or enable intelligent schedule control.

Replace `/config/www/central-heating-controller-card.js` with the attached JavaScript. Update the existing resource URL to `/local/central-heating-controller-card.js?v=1.6.0` (JavaScript module), then refresh.

Create an empty **Heating** dashboard and paste the attached `heating.yaml` into its Raw configuration editor. The three views share the existing resource. Your kiosk dashboard can stay as it is.

See [dashboard setup](https://github.com/andyedwards231/central-heating-controller/blob/main/docs/heating-dashboard.md) for UI installation and optional YAML dashboard registration.

Validated with 462 Python tests, 53 JavaScript tests and browser checks at desktop and phone widths.


## 1.5.0 — 2026-10-23

## Smart heating schedule preview

- Adds editable weekly comfort windows, configurable night times (23:00–07:00 by default), a 16°C night minimum and a dynamic daytime allowance up to 2°C.
- Simulates different setbacks and recovery start times using learned heating delay, heat loss, outdoor forecasts and known arrival times. Shows a separate 24-hour preview with expected heating shaded. Preview is enabled by default and **does not apply its targets**: the existing schedule remains in control.
- Adds Auto / Away / Off via `select.central_heating_controller_controller_mode`. These modes take effect immediately. Away holds the Eco temperature until a valid homeward journey or a tracked person returns after being away; someone already home when Away is selected must leave and return. Off turns the climate entity off.
- Adds a schedule editor to the main card. The High setting remains your comfort temperature. With no weekly periods entered, the preview uses your existing Home Assistant schedule.
- Cost optimisation uses predicted demand at a constant gas rate and accounts for estimated remaining recovery at the forecast boundary. It is a bounded search, not a guaranteed financial optimum. Uncalibrated or unreachable plans are labelled. Current heating-cost sensors and accuracy tracking continue to describe the live schedule.

## Install

Update through HACS and restart Home Assistant. Replace `/config/www/central-heating-controller-card.js` with the attached file, set the dashboard resource to `/local/central-heating-controller-card.js?v=1.5.0`, and refresh. Existing card YAML remains valid. Open **Schedule and night settings** on the main card to edit the preview.

Arrival preheating needs the configured homeward destination and a usable ETA. Without an ETA, existing immediate-preheat behaviour remains available, but the preview cannot promise an arrival temperature.


## 1.4.1 — 2026-10-23

Keep heating-cost learning diagnostics visible before a price is available. Home Assistant now shows unknown with a reason and calibration attributes instead of hiding those attributes behind unavailable. Add observation count and first/last observation times so collection can be verified before the first complete gas interval. No change to heating control or stored learning.

Restart Home Assistant after installing. The dashboard JavaScript is unchanged from v1.4.0; if not already copied, install the attached file separately in /config/www and refresh the dashboard.


## 1.4.0 — 2026-10-23

- Shade expected heating periods on the main control and visual cards, retaining
  the rendering and caching improvements from 1.3.1.
- Add optional predicted heating cost today and tomorrow sensors in GBP. Learn
  the demand-linked share of gas consumption from timestamped Octopus half-hour
  readings, using a fitted background allowance for shared-boiler hot water.
- Require varied observations across at least three dates, reject unstable fits,
  and expose calibration diagnostics. These are statistical heating estimates;
  hot-water use correlated with heating cannot be separated reliably.
- Ignore estimated, future and incomplete gas intervals. Persist learning for
  delayed readings, accept corrected intervals, and require full calendar-day
  coverage, including daylight-saving changes. No water meter is used.
- Hold the current GBP/kWh rate constant and exclude standing charges. Missing
  data or insufficient calibration leaves cost unavailable, never a partial total.

After updating the integration, restart Home Assistant and select the optional
gas sources in its configuration. Replace the dashboard JavaScript separately
and use `/local/central-heating-controller-card.js?v=1.4.0`, then fully refresh.


## 1.3.1 — 2026-10-22

- Skip dashboard renders when displayed entities and formatting preferences have
  not changed. The kiosk card tracks its configured status and forecast sources.
- Reuse date formatters and cached forecast markup. Keep the kiosk card, SVG and
  chart paths mounted while updating temperatures, labels and forecast geometry.
- Add update-dependency, formatter-cache and real-browser DOM regression checks.

Replace the optional JavaScript separately and change its resource URL to
`/local/central-heating-controller-card.js?v=1.3.1`, then fully refresh the browser.
HACS does not copy the card into `/config/www`. This patch changes no heating policy
or learned data. The fix removes avoidable rendering; it does not establish the
cause of Android low-memory kills or a measured long-term tablet improvement.

## 1.3.0 — 2026-10-22

- Add a separate compact kiosk forecast card with large current and target
  temperatures, a 24-hour forecast chart, and shaded expected heating periods.
- Keep kiosk wording minimal and chart height bounded; existing control and
  settings cards remain available in the same JavaScript resource.
- Update the optional card JavaScript separately after installing through HACS.

## 1.2.0 — 2026-10-21

- Learn from percentage heating demand (including Tado Hall Heating Power) without
  treating partial demand as continuously active full heating.
- Learn thermal response time and retain residual heat in temperature forecasts;
  estimate future demand from observed thermostat behaviour.
- Preserve forecast-error history across restarts and score fresh temperature
  reports, with MAE, bias and RMSE for 1-, 6- and 24-hour predictions.

- Add a 24-hour indoor temperature forecast using hourly weather, live outdoor
  temperature and the heating schedule, with persisted heating and cooling learning.
- Add an optional actual-heating sensor for thermostats without HVAC activity.
- Plot indoor predictions and targets in the control and visual Lovelace cards,
  distinguishing uncalibrated estimates and showing measured forecast errors.
- Respect occupancy, known arrivals, overrides, blast expiry and temperature units;
  keep forecast failures separate from heating control.
- Reject long telemetry gaps in the existing heating-rate learner.

After updating through HACS, restart Home Assistant and configure the weather,
outdoor temperature and heating activity/demand inputs. For the Hall Tado setup,
select `sensor.hall_heating_power` as the activity/demand source. The initial
forecast is uncalibrated until sufficient heating and cooling data is collected.

Also replace `/config/www/central-heating-controller-card.js` with the JavaScript
asset from this release and use `/local/central-heating-controller-card.js?v=1.2.0`
as the dashboard resource URL. HACS integration updates do not copy this optional
card into `/config/www` automatically.

## 1.1.0 — 2026-10-03

Requires Home Assistant Core 2026.9.3 or newer.

- Configured ETA sensors now require a valid future timestamp before preheating.
  Invalid, unavailable, unknown, blank, expired, or missing ETA values block it.
  Leaving the ETA sensor unconfigured still allows immediate preheating for a
  home destination.
- Prevent thermostat setpoints restored by our HVAC-mode command from becoming
  unintended manual overrides; re-read the target after mode changes.
- Retain command provenance through intermediate device reports and suppress
  repeated identical writes during the ten-second acknowledgement window.
- Reset the current heating-rate sample when the thermostat becomes unavailable.
- Update the Auto switch correctly while the thermostat is unavailable.
- Align new entity IDs with the documented dashboard configuration. The card
  also recognizes the older warm-up and preheat entity IDs.
- Accept fractional Unix timestamps in ETA sensor states.
- Add regression coverage, a test using real Home Assistant climate services,
  pinned Core 2026.9.3 test dependencies, and automated Python, JavaScript,
  hassfest, and HACS checks.

For Tado X, select its Matter climate entity and the `heat` mode. Adaptive learning
requires the entity to report `hvac_action: heating`; otherwise fallback timing
continues to work. Testing uses a simulated thermostat, not physical Tado hardware.

After updating in HACS, restart Home Assistant. If using the optional Lovelace
card, also copy the updated `www/central-heating-controller-card.js` to your
configuration's `www` directory and update its resource URL to
`/local/central-heating-controller-card.js?v=1.1.0`.
