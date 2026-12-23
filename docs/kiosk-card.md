# Kiosk chart

An optional, read-only chart for a wall tablet or an ordinary dashboard: the
temperature now, the target, and the next 24 hours with expected heating shaded.
The Heating screen in the sidebar does not need it.

1. Copy `www/central-heating-controller-card.js` to
   `/config/www/central-heating-controller-card.js`.
2. In **Settings → Dashboards → Resources**, add
   `/local/central-heating-controller-card.js?v=2.0.0` as a **JavaScript module**.
   If it is already there from an earlier version, change the number at the end.
3. Add the card:

```yaml
type: custom:central-heating-forecast-card
entity: sensor.central_heating_controller_status
```

If you renamed the forecast sensor, say so:

```yaml
type: custom:central-heating-forecast-card
entity: sensor.my_heating_status
entities:
  indoor_temperature_forecast: sensor.my_heating_forecast
```

Shading marks demand above 5%. It is an estimate, not a promise of when the
boiler will fire.

The card redraws only when something it shows changes, which matters on an old
tablet. `node --test tests/js/*.test.mjs` checks this, and
`tests/browser/forecast-rendering.html` checks it in a real browser when served
from this repository on localhost.
