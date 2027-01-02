"""Support for the cloud_gps service."""
import logging

from homeassistant.components.device_tracker.config_entry import TrackerEntity
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.core import callback
from homeassistant.const import (
    ATTR_GPS_ACCURACY,
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
)

from .helper import wgs84togcj02, gcj02_to_bd09
from .const import (
    COORDINATOR,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_ATTR_SHOW,
    CONF_MAP_GCJ_LAT,
    CONF_MAP_GCJ_LNG,
    CONF_MAP_BD_LAT,
    CONF_MAP_BD_LNG,
    CONF_WITH_MAP_CARD,
)

PARALLEL_UPDATES = 1
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Add cloud entities from a config_entry."""
    webhost = config_entry.data[CONF_WEB_HOST]
    attr_show = config_entry.options.get(CONF_ATTR_SHOW, True)
    with_map_card = config_entry.options.get(CONF_WITH_MAP_CARD, "none")
    coordinator = hass.data[DOMAIN][config_entry.entry_id][COORDINATOR]

    entities = [
        CloudGPSEntity(hass, webhost, imei, attr_show, with_map_card, coordinator)
        for imei in coordinator.data
    ]
    async_add_entities(entities, False)


class CloudGPSEntity(RestoreEntity, TrackerEntity):
    """Representation of a tracker entity with state restoration."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "cloud_device_tracker"
    _attr_should_poll = False

    def __init__(self, hass, webhost, imei, attr_show, with_map_card, coordinator):
        self._hass = hass
        self._imei = imei
        self._webhost = webhost
        self.coordinator = coordinator
        self._unique_id = None
        self._attr_show = attr_show
        self._with_map_card = with_map_card
        self._last_state = {
            "longitude": None,
            "latitude": None,
            "location_accuracy": 0,
            "source_type": "gps",
        }
        self._attrs = {}
        self._state_restored = False

        self._load_state()

    @property
    def unique_id(self):
        """Return a unique_id for this entity."""
        return self._unique_id

    @property
    def device_info(self):
        """Return the device info."""
        info = self.coordinator.data.get(self._imei, {})
        deviceinfo = info.get("deviceinfo", {})
        ident = self._unique_id or info.get("location_key") or self._imei
        return {
            "identifiers": {(DOMAIN, ident)},
            "name": self._imei,
            "manufacturer": self._webhost,
            "entry_type": DeviceEntryType.SERVICE,
            "model": deviceinfo.get("device_model", ""),
            "sw_version": deviceinfo.get("sw_version", ""),
        }

    @property
    def icon(self):
        """Return the icon."""
        return "mdi:car"

    @property
    def longitude(self):
        return self._last_state["longitude"]

    @property
    def latitude(self):
        return self._last_state["latitude"]

    @property
    def location_accuracy(self):
        return self._last_state["location_accuracy"]

    @property
    def source_type(self):
        return self._last_state["source_type"]

    @property
    def extra_state_attributes(self):
        return self._attrs

    def _position_filtered(self):
        """位置被距离阈值过滤时为 True（仅途强在线会设置该标记）。"""
        data = self.coordinator.data.get(self._imei) or {}
        return bool(data.get("position_filtered")) and self._last_state["latitude"] is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator (supports immediate MQTT push)."""
        if self._position_filtered():
            _LOGGER.debug("%s 位置变化小于阈值，跳过状态写入", self._imei)
            return
        self._load_state()
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """Connect to coordinator and restore state."""
        await super().async_added_to_hass()

        if (last_state := await self.async_get_last_state()) is not None:
            data = self.coordinator.data.get(self._imei)
            has_valid_coord = bool(
                data and (float(data.get("thislon") or 0.0) != 0.0 or float(data.get("thislat") or 0.0) != 0.0)
            )
            if not has_valid_coord:
                self._last_state["longitude"] = last_state.attributes.get(ATTR_LONGITUDE)
                self._last_state["latitude"] = last_state.attributes.get(ATTR_LATITUDE)
                self._last_state["location_accuracy"] = last_state.attributes.get(ATTR_GPS_ACCURACY, 0)
                self._last_state["source_type"] = last_state.attributes.get("source_type", "gps")
                if not data:
                    self._attrs = {
                        k: v
                        for k, v in last_state.attributes.items()
                        if k not in (ATTR_LONGITUDE, ATTR_LATITUDE, ATTR_GPS_ACCURACY, "source_type")
                    }
                self._state_restored = True
                _LOGGER.debug("Restored last coordinates for %s", self.entity_id)

        self.async_on_remove(
            self.coordinator.async_add_listener(self._handle_coordinator_update)
        )

        # 首次挂载始终写入一次初始状态，避免新实体卡在 unknown
        if self.coordinator.data.get(self._imei):
            self._load_state()
            self.async_write_ha_state()

    def _load_state(self):
        data = self.coordinator.data.get(self._imei)
        if not data:
            _LOGGER.debug("%s has no new coordinator data, keeping last known state.", self._imei)
            return

        self._unique_id = data.get("location_key")
        lon = float(data.get("thislon") or 0.0)
        lat = float(data.get("thislat") or 0.0)

        if lon != 0.0 or lat != 0.0:
            self._last_state["longitude"] = lon
            self._last_state["latitude"] = lat
        self._last_state["location_accuracy"] = int(float(data.get("accuracy") or 0))
        self._last_state["source_type"] = data.get("source_type", "gps")

        attrs = {"status": data.get("status", "unknown")}
        if data.get("imei"):
            attrs["imei"] = data["imei"]
        if self._with_map_card not in ("none", None, ""):
            attrs["custom_ui_more_info"] = self._with_map_card

        if self._attr_show:
            for key, value in data.get("attrs", {}).items():
                attrs[key] = value
            if data.get("deviceinfo", {}).get("expiration"):
                attrs["expiration"] = data["deviceinfo"]["expiration"]

            valid_lon = self._last_state["longitude"]
            valid_lat = self._last_state["latitude"]
            if valid_lon is not None and valid_lat is not None and (valid_lon != 0.0 or valid_lat != 0.0):
                gcjdata = wgs84togcj02(valid_lon, valid_lat)
                attrs[CONF_MAP_GCJ_LAT] = gcjdata[1]
                attrs[CONF_MAP_GCJ_LNG] = gcjdata[0]
                bddata = gcj02_to_bd09(gcjdata[0], gcjdata[1])
                attrs[CONF_MAP_BD_LAT] = bddata[1]
                attrs[CONF_MAP_BD_LNG] = bddata[0]

        self._attrs = attrs
