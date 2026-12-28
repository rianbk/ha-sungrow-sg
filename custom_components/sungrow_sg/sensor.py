"""Sensors for a Sungrow SG inverter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SungrowConfigEntry, SungrowCoordinator
from .overflowev import STATUSES
from .sungrow.registers import WORK_STATES


@dataclass(frozen=True, kw_only=True)
class SungrowSensorDescription(SensorEntityDescription):
    """Describes one Sungrow sensor; key is the register-map value name."""


def _power(key: str, enabled: bool = True) -> SungrowSensorDescription:
    return SungrowSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_registry_enabled_default=enabled,
    )


def _energy(key: str) -> SungrowSensorDescription:
    return SungrowSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
    )


def _diag(key: str, device_class: SensorDeviceClass, unit: str, precision: int) -> SungrowSensorDescription:
    return SungrowSensorDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=unit,
        suggested_display_precision=precision,
        entity_category=EntityCategory.DIAGNOSTIC,
    )


SENSORS: tuple[SungrowSensorDescription, ...] = (
    _power("active_power"),
    _power("dc_power", enabled=False),
    _power("load_power"),
    _power("grid_import_power"),
    _power("grid_export_power"),
    _power("meter_power", enabled=False),
    _energy("daily_yield"),
    _energy("total_yield"),
    _energy("daily_export"),
    _energy("total_export"),
    _energy("daily_import"),
    _energy("total_import"),
    _energy("daily_direct_consumption"),
    _energy("total_direct_consumption"),
    SungrowSensorDescription(
        key="work_state",
        translation_key="work_state",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(WORK_STATES.values())),
    ),
    _diag("internal_temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, 1),
    _diag("grid_voltage", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, 1),
    _diag("grid_frequency", SensorDeviceClass.FREQUENCY, UnitOfFrequency.HERTZ, 2),
    _diag("mppt1_voltage", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, 1),
    _diag("mppt1_current", SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE, 1),
    _diag("mppt2_voltage", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, 1),
    _diag("mppt2_current", SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE, 1),
    SungrowSensorDescription(
        key="power_factor",
        translation_key="power_factor",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SungrowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [SungrowSensor(coordinator, description) for description in SENSORS]
    if coordinator.uploader is not None:
        entities.append(PVOutputLastUploadSensor(coordinator))
    if coordinator.pusher is not None:
        entities.append(OverflowEVStatusSensor(coordinator))
    async_add_entities(entities)


def _device_info(coordinator: SungrowCoordinator) -> DeviceInfo:
    data = coordinator.data
    serial = str(data["serial_number"])
    code = data["device_type_code"]
    return DeviceInfo(
        identifiers={(DOMAIN, serial)},
        manufacturer="Sungrow",
        model=data.get("device_model") or ("Unknown" if code is None else f"Unknown ({code:#06x})"),
        name=coordinator.config_entry.title,
        serial_number=serial,
    )


class SungrowSensor(CoordinatorEntity[SungrowCoordinator], SensorEntity):
    """One value read from the inverter."""

    _attr_has_entity_name = True
    entity_description: SungrowSensorDescription

    def __init__(self, coordinator: SungrowCoordinator, description: SungrowSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data['serial_number']}_{description.key}"
        self._attr_device_info = _device_info(coordinator)

    @property
    def native_value(self) -> int | float | str | None:
        value = self.coordinator.data.get(self.entity_description.key)
        options = self.entity_description.options
        if options is not None and value not in options:
            return None  # an undocumented state code: unknown rather than an invalid option
        return value


class PVOutputLastUploadSensor(CoordinatorEntity[SungrowCoordinator], SensorEntity):
    """When the last PVOutput upload succeeded; the last error, if any, as an attribute."""

    _attr_has_entity_name = True
    _attr_translation_key = "pvoutput_last_upload"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SungrowCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.data['serial_number']}_pvoutput_last_upload"
        self._attr_device_info = _device_info(coordinator)

    @property
    def available(self) -> bool:
        return True  # reflects the uploader, not whether the inverter answered the last poll

    @property
    def native_value(self) -> datetime | None:
        assert self.coordinator.uploader is not None
        return self.coordinator.uploader.last_upload

    @property
    def extra_state_attributes(self) -> dict[str, str | int | None]:
        assert self.coordinator.uploader is not None
        return {"last_error": self.coordinator.uploader.last_error, "queued": len(self.coordinator.uploader.queue)}


class OverflowEVStatusSensor(CoordinatorEntity[SungrowCoordinator], SensorEntity):
    """Whether the latest push to OverflowEV worked; the error, if any, as an attribute.

    A status rather than a time: a timestamp would write a new state on every poll.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "overflowev_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUSES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SungrowCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.data['serial_number']}_overflowev_status"
        self._attr_device_info = _device_info(coordinator)

    @property
    def available(self) -> bool:
        return True  # reflects the push, not whether the inverter answered the last poll

    @property
    def native_value(self) -> str:
        assert self.coordinator.pusher is not None
        return self.coordinator.pusher.status

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        assert self.coordinator.pusher is not None
        return {"last_error": self.coordinator.pusher.last_error}
