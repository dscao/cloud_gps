"""button Entities"""
import logging

from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.components.button import ButtonEntity
from homeassistant.const import (
    CONF_USERNAME,
    CONF_PASSWORD,
)

from .const import (
    COORDINATOR,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_BUTTONS,
    MQTT_MANAGER,
)

_LOGGER = logging.getLogger(__name__)

BUTTON_TYPES = {
    "bell": {
        "label": "bell",
        "name": "bell",
        "icon": "mdi:bell",
        "device_class": "restart",
    },
    "nowtrack": {
        "label": "nowtrack",
        "name": "nowtrack",
        "icon": "mdi:map-marker-check",
        "device_class": "restart",
    },
    "reboot": {
        "label": "reboot",
        "name": "reboot",
        "icon": "mdi:restart",
        "device_class": "restart",
    },
    "openseat": {
        "label": "openseat",
        "name": "openseat",
        "icon": "mdi:seat-outline",
        "device_class": "restart",
    },
}

BUTTON_TYPES_KEYS = set(BUTTON_TYPES.keys())


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Add button entities from a config_entry."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][COORDINATOR]
    webhost = config_entry.data[CONF_WEB_HOST]
    username = config_entry.data[CONF_USERNAME]
    password = config_entry.data[CONF_PASSWORD]
    enabled_buttons = [s for s in config_entry.options.get(CONF_BUTTONS, []) if s in BUTTON_TYPES_KEYS]

    for coordinatordata in coordinator.data:
        buttons = []
        mqtt_manager = hass.data[DOMAIN][config_entry.entry_id].get(MQTT_MANAGER)
        for button_type in enabled_buttons:
            buttons.append(
                CloudGPSButtonEntity(
                    hass,
                    webhost,
                    username,
                    password,
                    coordinatordata,
                    BUTTON_TYPES[button_type],
                    coordinator,
                    mqtt_manager,
                )
            )
        async_add_entities(buttons, False)


class CloudGPSButtonEntity(ButtonEntity):
    """Define a button entity."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hass, webhost, username, password, imei, description, coordinator, mqtt_manager=None):
        """Initialize."""
        super().__init__()
        self._attr_icon = description["icon"]
        self._hass = hass
        self._description = description
        self._webhost = webhost
        self._username = username
        self._password = password
        self._imei = imei
        self.coordinator = coordinator
        self._unique_id = f"{self.coordinator.data[self._imei]['location_key']}-{description['label']}"
        self._attr_translation_key = f"{description['name']}"
        self._last_response = None
        self._button = None

        if webhost == "tuqiang123.com":
            from .tuqiang123_data_fetcher import DataButton
        elif webhost == "hellobike.com":
            from .hellobike_data_fetcher import DataButton
        elif webhost == "gps_mqtt":
            from .gps_mqtt_data_fetcher import DataButton
        elif webhost == "niu.com":
            from .niu_data_fetcher import DataButton
        else:
            _LOGGER.error("配置的实体平台不支持，请不要启用此按钮实体！")
            return

        if webhost == "gps_mqtt":
            self._button = DataButton(hass, username, password, imei, mqtt_manager)
        else:
            self._button = DataButton(hass, username, password, imei)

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
    def available(self):
        """Return availability."""
        return self.coordinator.data.get(self._imei, {}).get("attrs", {}).get("onlinestatus", "") == "在线"

    @property
    def device_class(self):
        """Return the device class."""
        return self._description.get("device_class")

    @property
    def extra_state_attributes(self):
        """Return extra state attributes."""
        attrs = {}
        device_data = self.coordinator.data.get(self._imei)
        if device_data:
            attrs["querytime"] = device_data.get("attrs", {}).get("querytime")
        if self._last_response:
            attrs["last_response"] = self._last_response
        return attrs

    async def async_press(self) -> None:
        """Handle the button press."""
        if not self._button:
            return

        resp = None
        label = self._description["label"]
        if self._webhost == "hellobike.com" and label == "bell":
            resp = await self._button._action("rent.order.bell")
        elif self._webhost == "tuqiang123.com" and label == "nowtrack":
            resp = await self._button._action("立即定位")
        elif self._webhost == "gps_mqtt" and label == "nowtrack":
            resp = await self._button._action({"cmd": "dw"})
        elif self._webhost == "gps_mqtt" and label == "reboot":
            resp = await self._button._action({"cmd": "reboot"})
        elif self._webhost == "niu.com" and label == "openseat":
            resp = await self._button._action("cushion_lock_on")

        if resp is not None:
            if isinstance(resp, dict):
                self._last_response = f"Code: {resp.get('code', 'N/A')}, Msg: {resp.get('msg', 'N/A')}"
            else:
                self._last_response = str(resp)
            _LOGGER.info("按钮 %s 操作结果: %s", self.entity_id, self._last_response)

        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """Connect to coordinator updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(self.async_write_ha_state)
        )
