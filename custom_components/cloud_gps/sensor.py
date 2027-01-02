"""sensor Entities."""
import logging
import math
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers import entity_registry as er
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import callback

from .const import (
    COORDINATOR,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_SENSORS,
    KEY_ADDRESS,
    KEY_LASTSTOPTIME,
    KEY_LASTRUNTIME,
    KEY_LASTONLINETIME,
    KEY_LASTOFFLINETIME,
    KEY_LASTSEEN,
    KEY_PARKING_TIME,
    KEY_SPEED,
    KEY_TOTALKM,
    KEY_STATUS,
    KEY_ACC,
    KEY_BATTERY,
    KEY_BATTERY_STATUS,
    KEY_RUNORSTOP,
    KEY_SHAKE,
    KEY_SLEEP_MODE,
    KEY_LOW_VOLTAGE,
    KEY_OFFLINE_REASON,
    KEY_TODAY_DIS,
    KEY_YESTERDAY_DIS,
    KEY_MONTH_DIS,
    KEY_YEAR_DIS,
    KEY_CHARGE_DURATION,
    KEY_CHARGE_DISTANCE,
    CHARGE_STATS_PLATFORMS,
)

_LOGGER = logging.getLogger(__name__)

SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key=KEY_ADDRESS,
        name="address",
        icon="mdi:map",
    ),
    SensorEntityDescription(
        key=KEY_PARKING_TIME,
        name="parkingtime",
        icon="mdi:parking",
    ),
    SensorEntityDescription(
        key=KEY_LASTSTOPTIME,
        name="laststoptime",
        icon="mdi:timer-stop",
    ),
    SensorEntityDescription(
        key=KEY_LASTRUNTIME,
        name="lastruntime",
        icon="mdi:timer-star",
    ),
    SensorEntityDescription(
        key=KEY_LASTOFFLINETIME,
        name="lastofflinetime",
        icon="mdi:timer-stop",
    ),
    SensorEntityDescription(
        key=KEY_LASTONLINETIME,
        name="lastonlinetime",
        icon="mdi:timer-star",
    ),
    SensorEntityDescription(
        key=KEY_SPEED,
        name="speed",
        native_unit_of_measurement="km/h",
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key=KEY_TOTALKM,
        name="totalkm",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key=KEY_STATUS,
        name="status",
        icon="mdi:car-brake-alert",
    ),
    SensorEntityDescription(
        key=KEY_ACC,
        name="acc",
        icon="mdi:engine",
    ),
    SensorEntityDescription(
        key=KEY_RUNORSTOP,
        name="runorstop",
        icon="mdi:run",
    ),
    SensorEntityDescription(
        key=KEY_SHAKE,
        name="shake",
        icon="mdi:vibrate",
    ),
    SensorEntityDescription(
        key=KEY_BATTERY,
        name="powbattery",
        native_unit_of_measurement="V",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:car-battery",
    ),
    SensorEntityDescription(
        key=KEY_BATTERY_STATUS,
        name="battery_status",
        icon="mdi:battery",
    ),
    SensorEntityDescription(
        key=KEY_SLEEP_MODE,
        name="sleep_mode",
        icon="mdi:sleep",
    ),
    SensorEntityDescription(
        key=KEY_LOW_VOLTAGE,
        name="low_voltage",
        icon="mdi:battery-alert",
    ),
    SensorEntityDescription(
        key=KEY_OFFLINE_REASON,
        name="offline_reason",
        icon="mdi:cloud-off-outline",
    ),
    SensorEntityDescription(
        key=KEY_LASTSEEN,
        name="lastseen",
        icon="mdi:eye-check",
    ),
    SensorEntityDescription(
        key=KEY_TODAY_DIS,
        name="today_dis",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:map-marker-distance",
    ),
    SensorEntityDescription(
        key=KEY_YESTERDAY_DIS,
        name="yesterday_dis",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:map-marker-distance",
    ),
    SensorEntityDescription(
        key=KEY_MONTH_DIS,
        name="month_dis",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:map-marker-distance",
    ),
    SensorEntityDescription(
        key=KEY_YEAR_DIS,
        name="year_dis",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:map-marker-distance",
    ),
    SensorEntityDescription(
        key=KEY_CHARGE_DURATION,
        name="charge_duration",
        icon="mdi:battery-clock",
    ),
    SensorEntityDescription(
        key=KEY_CHARGE_DISTANCE,
        name="charge_distance",
        native_unit_of_measurement="km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:battery-arrow-up-outline",
    ),
)

SENSOR_TYPES_MAP = {description.key: description for description in SENSOR_TYPES}
SENSOR_TYPES_KEYS = {description.key for description in SENSOR_TYPES}


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Add sensor entities from a config_entry."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][COORDINATOR]
    webhost = config_entry.data[CONF_WEB_HOST]
    enabled_sensors = [s for s in config_entry.options.get(CONF_SENSORS, []) if s in SENSOR_TYPES_KEYS]

    entity_registry = er.async_get(hass) if webhost in CHARGE_STATS_PLATFORMS else None

    for coordinatordata in coordinator.data:
        sensors = []
        charge_tracking_enabled = (
            webhost in CHARGE_STATS_PLATFORMS
            and coordinator.charge_tracking_enabled(coordinatordata)
        )
        device_sensors = [
            sensor_type
            for sensor_type in enabled_sensors
            if sensor_type not in (KEY_CHARGE_DURATION, KEY_CHARGE_DISTANCE)
            or charge_tracking_enabled
        ]
        if charge_tracking_enabled:
            for charge_sensor in (KEY_CHARGE_DURATION, KEY_CHARGE_DISTANCE):
                if charge_sensor not in device_sensors:
                    device_sensors.append(charge_sensor)
        elif entity_registry is not None:
            location_key = coordinator.data[coordinatordata].get("location_key")
            if location_key:
                for charge_sensor in (KEY_CHARGE_DURATION, KEY_CHARGE_DISTANCE):
                    entity_id = entity_registry.async_get_entity_id(
                        "sensor", DOMAIN, f"{location_key}-{charge_sensor}"
                    )
                    if entity_id:
                        entity_registry.async_remove(entity_id)

        for sensor_type in device_sensors:
            sensors.append(
                CloudGPSSensorEntity(webhost, coordinatordata, SENSOR_TYPES_MAP[sensor_type], coordinator)
            )
        async_add_entities(sensors, False)


class CloudGPSSensorEntity(CoordinatorEntity, SensorEntity):
    """Define a sensor entity driven by coordinator updates."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, webhost, imei, description, coordinator):
        """Initialize."""
        super().__init__(coordinator)
        self.entity_description = description
        self._webhost = webhost
        self._imei = imei
        self._unique_id = f"{self.coordinator.data[self._imei]['location_key']}-{description.key}"
        self._attr_translation_key = f"{self.entity_description.name}"
        self._state = None
        self._attrs = {}

        self._load_state()

    @property
    def unique_id(self):
        return self._unique_id

    @property
    def device_info(self):
        """Return the device info."""
        info = self.coordinator.data.get(self._imei, {})
        deviceinfo = info.get("deviceinfo", {})
        return {
            "identifiers": {(DOMAIN, info.get("location_key", self._imei))},
            "name": self._imei,
            "manufacturer": self._webhost,
            "entry_type": DeviceEntryType.SERVICE,
            "model": deviceinfo.get("device_model", ""),
            "sw_version": deviceinfo.get("sw_version", ""),
        }

    @property
    def native_value(self):
        """Return the native value of the sensor."""
        return self._state

    @property
    def extra_state_attributes(self):
        return self._attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator (supports immediate MQTT push)."""
        self._load_state()
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """Call when entity is added to hass."""
        await super().async_added_to_hass()
        if self.coordinator.data.get(self._imei):
            self._load_state()
            self.async_write_ha_state()

    @staticmethod
    def _numeric_state(value):
        """Return a finite numeric sensor state, or None for invalid source data."""
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _load_state(self):
        """Load state from coordinator data."""
        device_data = self.coordinator.data.get(self._imei)
        if not device_data:
            _LOGGER.debug("No data yet for %s, keeping last known state: %s", self._imei, self._state)
            return

        attrs = device_data.get("attrs", {})
        key = self.entity_description.key

        if not isinstance(attrs, dict):
            self._state = None
            self._attrs = {} if key == KEY_CHARGE_DURATION else {"querytime": None}
            return

        if key == KEY_PARKING_TIME:
            self._state = attrs.get("parkingtime")
        elif key == KEY_LASTSTOPTIME:
            self._state = attrs.get("laststoptime")
        elif key == KEY_LASTRUNTIME:
            self._state = attrs.get("lastruntime")
        elif key == KEY_LASTONLINETIME:
            self._state = attrs.get("lastonlinetime")
        elif key == KEY_LASTOFFLINETIME:
            self._state = attrs.get("lastofflinetime")
        elif key == KEY_LASTSEEN:
            self._state = attrs.get("lastseen")
        elif key == KEY_ADDRESS:
            self._state = attrs.get("address")
        elif key == KEY_SPEED:
            self._state = self._numeric_state(attrs.get("speed"))
        elif key == KEY_TOTALKM:
            total_km = self._numeric_state(attrs.get("totalKm"))
            self._state = round(total_km, 2) if total_km is not None else None
        elif key == KEY_ACC:
            self._state = attrs.get("acc")
        elif key == KEY_RUNORSTOP:
            self._state = attrs.get("runorstop")
        elif key == KEY_SHAKE:
            self._state = attrs.get("shake")
        elif key == KEY_BATTERY:
            self._state = self._numeric_state(attrs.get("powbatteryvoltage"))
        elif key == KEY_BATTERY_STATUS:
            self._state = attrs.get("battery_status")
        elif key == KEY_SLEEP_MODE:
            self._state = attrs.get("sleep_mode")
        elif key == KEY_LOW_VOLTAGE:
            self._state = attrs.get("low_voltage")
        elif key == KEY_OFFLINE_REASON:
            self._state = attrs.get("offline_reason")
        elif key == KEY_STATUS:
            self._state = device_data.get("status")
        elif key == KEY_TODAY_DIS:
            self._state = self._numeric_state(attrs.get("today_dis"))
        elif key == KEY_YESTERDAY_DIS:
            self._state = self._numeric_state(attrs.get("yesterday_dis"))
        elif key == KEY_MONTH_DIS:
            self._state = self._numeric_state(attrs.get("month_dis"))
        elif key == KEY_YEAR_DIS:
            self._state = self._numeric_state(attrs.get("year_dis"))
        elif key == KEY_CHARGE_DURATION:
            self._state = attrs.get("charge_duration")
        elif key == KEY_CHARGE_DISTANCE:
            self._state = self._numeric_state(attrs.get("charge_distance"))

        if key == KEY_CHARGE_DURATION:
            # 不写入每秒变化的 querytime，仅保留低频变化的充电诊断属性，避免 recorder 刷盘
            self._attrs = {
                "charge_mode": attrs.get("charge_mode"),
                "charge_interval_days": attrs.get("charge_interval_days"),
                "charge_full_voltage": attrs.get("charge_full_voltage"),
                "charge_peak_voltage": attrs.get("charge_peak_voltage"),
                "charge_in_progress": attrs.get("charge_in_progress"),
            }
            return

        extra = {"querytime": attrs.get("querytime")}
        if key == KEY_BATTERY and "lv_sync_status" in attrs:
            extra.update(
                {
                    "low_voltage": attrs.get("low_voltage"),
                    "low_volt_cutoff": attrs.get("low_volt_cutoff"),
                    "low_volt_recover": attrs.get("low_volt_recover"),
                    "device_low_volt_cutoff": attrs.get("device_low_volt_cutoff"),
                    "device_low_volt_recover": attrs.get("device_low_volt_recover"),
                    "lv_flymode": attrs.get("lv_flymode"),
                    "lv_sync_status": attrs.get("lv_sync_status"),
                }
            )
        self._attrs = extra
