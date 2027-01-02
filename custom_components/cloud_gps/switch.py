"""switch Entities"""
import logging
import asyncio

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.components.switch import (
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import (
    CONF_USERNAME,
    CONF_PASSWORD,
)

from .const import (
    COORDINATOR,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_SWITCHS,
    MQTT_MANAGER,
)

_LOGGER = logging.getLogger(__name__)


SWITCH_TYPES: tuple[SwitchEntityDescription, ...] = (
    SwitchEntityDescription(
        key="defence",
        name="defence",
        icon="mdi:shield",
    ),
    SwitchEntityDescription(
        key="open_lock",
        name="open_lock",
        icon="mdi:lock-open",
    ),
    SwitchEntityDescription(
        key="open_lock2",
        name="open_lock2",
        icon="mdi:lock-open-outline",
    ),
    SwitchEntityDescription(
        key="defencemode",
        name="defencemode",
        icon="mdi:lock-open",
    ),
)

SWITCH_TYPES_MAP = {description.key: description for description in SWITCH_TYPES}
SWITCH_TYPES_KEYS = {description.key for description in SWITCH_TYPES}


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Add Switch entities from a config_entry."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][COORDINATOR]
    webhost = config_entry.data[CONF_WEB_HOST]
    username = config_entry.data[CONF_USERNAME]
    password = config_entry.data[CONF_PASSWORD]
    enabled_switchs = [s for s in config_entry.options.get(CONF_SWITCHS, []) if s in SWITCH_TYPES_KEYS]

    for coordinatordata in coordinator.data:
        switchs = []
        mqtt_manager = hass.data[DOMAIN][config_entry.entry_id].get(MQTT_MANAGER)
        for switch_type in enabled_switchs:
            switchs.append(
                CloudGPSSwitchEntity(
                    hass,
                    webhost,
                    username,
                    password,
                    coordinatordata,
                    SWITCH_TYPES_MAP[switch_type],
                    coordinator,
                    mqtt_manager,
                )
            )
        async_add_entities(switchs, False)


class CloudGPSSwitchEntity(SwitchEntity):
    """Define a switch entity."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hass, webhost, username, password, imei, description, coordinator, mqtt_manager=None):
        """Initialize."""
        super().__init__()
        self.entity_description = description
        self._hass = hass
        self._webhost = webhost
        self._username = username
        self._password = password
        self._imei = imei
        self.coordinator = coordinator
        self._unique_id = f"{self.coordinator.data[self._imei]['location_key']}-{description.key}"
        self._attr_translation_key = f"{self.entity_description.name}"

        self._is_on = None
        self._doing = False
        self._last_response = None

        if webhost == "tuqiang123.com":
            from .tuqiang123_data_fetcher import DataSwitch
        elif webhost == "hellobike.com":
            from .hellobike_data_fetcher import DataSwitch
        elif webhost == "gps_mqtt":
            from .gps_mqtt_data_fetcher import DataSwitch
        elif webhost == "niu.com":
            from .niu_data_fetcher import DataSwitch
        else:
            _LOGGER.error("配置的实体平台不支持，请不要启用此开关实体！")
            self._switch = None
            return

        if webhost == "gps_mqtt":
            self._switch = DataSwitch(hass, username, password, imei, mqtt_manager)
        else:
            self._switch = DataSwitch(hass, username, password, imei)

        self._sync_state_from_coordinator()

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
    def is_on(self):
        """Check if switch is on."""
        return self._is_on

    @property
    def available(self):
        """Return availability."""
        attrs = self.coordinator.data.get(self._imei, {}).get("attrs", {})
        if attrs.get("onlinestatus", "") != "在线":
            return False

        if self._webhost == "tuqiang123.com" and self.entity_description.key == "defence":
            if attrs.get("defence_mode", "") == "自动":
                return False

        return True

    @property
    def extra_state_attributes(self):
        attrs = {}
        device_data = self.coordinator.data.get(self._imei)
        if device_data:
            attrs["querytime"] = device_data.get("attrs", {}).get("querytime")
        if self._last_response:
            attrs["last_command_response"] = self._last_response
        return attrs

    def _sync_state_from_coordinator(self):
        """Sync switch on/off state from coordinator data."""
        if self._doing:
            return
        device_data = self.coordinator.data.get(self._imei)
        if not device_data:
            return
        attrs = device_data.get("attrs", {})
        key = self.entity_description.key

        if self._webhost == "hellobike.com":
            if key == "defence":
                self._is_on = attrs.get("defence") == "已设防"
            elif key == "defencemode":
                self._is_on = attrs.get("acc") == "已开锁"
        elif self._webhost == "tuqiang123.com":
            if key == "defencemode":
                self._is_on = attrs.get("defence_mode") == "自动"
        elif self._webhost == "gps_mqtt":
            if key == "open_lock":
                self._is_on = attrs.get("In1") == 1
            elif key == "open_lock2":
                self._is_on = attrs.get("In2") == 1
        elif self._webhost == "niu.com":
            if key == "open_lock":
                self._is_on = attrs.get("acc") == "已开锁"

    async def _execute_command(self, target_on: bool):
        if not self._switch:
            return

        self._doing = True
        self._is_on = target_on
        self.async_write_ha_state()

        attrs = dict(self.coordinator.data.get(self._imei, {}).get("attrs", {}))
        if self._webhost == "tuqiang123.com":
            resp = (
                await self._switch._turn_on(self.entity_description.key, attrs)
                if target_on
                else await self._switch._turn_off(self.entity_description.key, attrs)
            )
        else:
            resp = (
                await self._switch._turn_on(self.entity_description.key)
                if target_on
                else await self._switch._turn_off(self.entity_description.key)
            )

        if resp is not None:
            if isinstance(resp, dict):
                self._last_response = f"Code: {resp.get('code', '')}, Msg: {resp.get('msg', '')}"
            else:
                self._last_response = str(resp)
            _LOGGER.info(
                "设备 %s 下发%s (%s) 指令结果: %s",
                self._imei,
                "开启" if target_on else "关闭",
                self.entity_description.key,
                self._last_response,
            )

        await asyncio.sleep(4)
        self._doing = False
        if self._webhost == "gps_mqtt":
            self._sync_state_from_coordinator()
            self.async_write_ha_state()
        else:
            await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs):
        """Turn switch on."""
        await self._execute_command(True)

    async def async_turn_off(self, **kwargs):
        """Turn switch off."""
        await self._execute_command(False)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync_state_from_coordinator()
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """Connect to coordinator updates."""
        self.async_on_remove(
            self.coordinator.async_add_listener(self._handle_coordinator_update)
        )
        self._sync_state_from_coordinator()
        self.async_write_ha_state()
