export const STATUS = "sensor.central_heating_controller_status";
export const FORECAST = "sensor.central_heating_controller_indoor_temperature_forecast";

/** A made-up Home Assistant with just what the kiosk card reads. */
export function createHass({ states = {}, hass = {} } = {}) {
  return {
    states: {
      [STATUS]: { state: "comfort", attributes: { current_temperature: 16.8, effective_target_temperature: 20 } },
      ...states,
    },
    ...hass,
  };
}
