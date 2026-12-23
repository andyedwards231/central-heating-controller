"""Data models for the central heating controller."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .coordinator import ControllerCoordinator


class ControllerStatus(StrEnum):
    """Possible central heating controller states."""

    HIGH = "high"
    LOW = "low"
    PREHEATING = "pre_heating"
    AWAY = "away"
    OFF = "off"
    HEAT_BLAST = "heat_blast"
    MANUAL_OVERRIDE = "manual_override"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ControllerSettings:
    """User-editable controller settings."""

    high_temperature: float
    low_temperature: float
    eco_temperature: float
    fallback_warmup_minutes: int
    maximum_warmup_minutes: int
    active_hvac_mode: str
    destination_home_override: str | None


@dataclass(frozen=True)
class ControlInputs:
    """Complete input snapshot for one policy evaluation."""

    thermostat_available: bool
    auto_mode: bool
    blast_active: bool
    manual_override_target: float | None
    occupied: bool
    schedule_high: bool
    journey_home: bool
    preheat_ready: bool
    current_temperature: float | None
    high_temperature: float
    low_temperature: float
    eco_temperature: float
    active_hvac_mode: str
    evaluated_at: datetime
    blast_target: float | None = None
    night: bool = False
    night_temperature: float | None = None


@dataclass(frozen=True)
class ControlResult:
    """Command intent and status produced by policy evaluation."""

    status: ControllerStatus
    target_temperature: float | None
    hvac_mode: str | None
    reason: str


JsonPrimitive = str | int | float | bool | None


@dataclass
class PersistentState:
    """Validated state retained across Home Assistant restarts.

    Validation of untrusted serialized values is performed field-by-field by
    ``ControllerStore`` so a damaged field cannot invalidate its neighbours.
    """

    auto_mode: bool = True
    # Starting early for comfort times: on unless someone turns it off, and only
    # used once learning has passed its checks (``smart_control_proven``).
    smart_control_enabled: bool = True
    smart_control_proven: bool = False
    forced_away: bool = False
    away_seen_absent: list[str] = field(default_factory=list)
    away_selected_at: datetime | None = None
    blast_until: datetime | None = None
    blast_target: float | None = None
    manual_override_target: float | None = None
    manual_override_fingerprint: tuple[JsonPrimitive, ...] | None = None
    learned_rate: float | None = None
    learned_sample_count: int = 0
    thermal_model: dict = field(default_factory=dict)
    forecast_accuracy: dict = field(default_factory=dict)
    # Set by "reset learning": nothing recorded before this is learned from.
    learning_since: datetime | None = None
    heating_cost: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)


@dataclass(frozen=True)
class TemperatureCapabilities:
    """Validated thermostat metadata published for entity consumers."""

    minimum: float
    maximum: float
    step: float | None
    unit: str


@dataclass(frozen=True)
class ControllerState:
    """Immutable state published by the coordinator after each evaluation.

    ``learned_rate`` is the thermal model's full-demand heat gain before heat
    loss, in the thermostat unit. Warm-up uses simulation, not this scalar.
    """

    result: ControlResult
    current_temperature: float | None
    learned_rate: float | None
    learned_trusted: bool
    arrival_time: datetime | None
    preheat_start_time: datetime | None
    warmup_minutes: float | int
    temperature_capabilities: TemperatureCapabilities | None = None
    auto_mode: bool = True
    temperature_forecast: dict = field(default_factory=dict)
    heating_cost: dict = field(default_factory=dict)
    smart_plan: dict = field(default_factory=dict)
    smart_readiness: dict = field(default_factory=dict)
    warmup_source: str = "fallback"

    @property
    def status(self) -> ControllerStatus:
        """Return the policy status for entity consumers."""
        return self.result.status


@dataclass(frozen=True)
class ControllerRuntimeData:
    """Runtime data owned by one config entry."""

    coordinator: "ControllerCoordinator"
