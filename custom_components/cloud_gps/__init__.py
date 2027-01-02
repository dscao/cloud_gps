"""
Support for cloud_gps
Author        : dscao
Github        : https://github.com/dscao
LastEditTime  : 2027-01-02
"""
import logging
import asyncio
import json
import time
import datetime
import requests
import re
import hashlib
import urllib.parse
import math
from importlib import import_module
from aiohttp.client_exceptions import ClientConnectorError

try:
    from async_timeout import timeout
except ImportError:
    from asyncio import timeout

from homeassistant.core import HomeAssistant
from homeassistant.core_config import Config
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
import homeassistant.util.dt as dt_util
from homeassistant.const import (
    Platform,
    CONF_USERNAME,
    CONF_PASSWORD,
)

from .helper import (
    gcj02towgs84,
    wgs84togcj02,
    gcj02_to_bd09,
    bd09_to_wgs84,
)

from .const import (
    COORDINATOR,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_GPS_CONVER,
    CONF_DEVICE_IMEI,
    UNDO_UPDATE_LISTENER,
    CONF_UPDATE_ADDRESSDISTANCE,
    CONF_POSITION_DISTANCE,
    CHARGE_INTERVAL_PREFIX,
    CONF_ADDRESSAPI,
    CONF_ADDRESSAPI_KEY,
    CONF_PRIVATE_KEY,
    CONF_UPDATE_INTERVAL,
    CONF_LOW_VOLT_CUTOFF,
    CONF_LOW_VOLT_RECOVER,
    CONF_LOW_VOLT_FLYMODE,
    MQTT_MANAGER,
)

TYPE_GEOFENCE = "Geofence"
__version__ = "2027.1.2"

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR, Platform.SWITCH, Platform.BUTTON]

PLATFORM_MODULE_MAP = {
    "gooddriver.cn": "gooddriver_data_fetcher",
    "tuqiang123.com": "tuqiang123_data_fetcher",
    "tuqiang.net": "tuqiangnet_data_fetcher",
    "cmobd.com": "cmobd_data_fetcher",
    "niu.com": "niu_data_fetcher",
    "hellobike.com": "hellobike_data_fetcher",
    "auto.amap.com": "autoamap_data_fetcher",
    "macless_haystack": "macless_haystack_data_fetcher",
    "gps_mqtt": "gps_mqtt_data_fetcher",
}


async def async_setup(hass: HomeAssistant, config: Config) -> bool:
    """Set up configured cloud_gps."""
    hass.data.setdefault(DOMAIN, {})
    return True


def _get_charge_intervals(entry, device_imei):
    """Return validated per-device charging intervals in whole days."""
    intervals = {}
    for imei in device_imei:
        imei = str(imei)
        value = entry.options.get(
            CHARGE_INTERVAL_PREFIX + imei,
            entry.data.get(CHARGE_INTERVAL_PREFIX + imei, 0),
        )
        if isinstance(value, bool):
            continue
        try:
            days = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < days <= 365:
            intervals[imei] = days
    return intervals


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up cloud_gps as config entry."""
    titlename = entry.title
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    webhost = entry.data[CONF_WEB_HOST]
    gps_conver = entry.options.get(CONF_GPS_CONVER, "wgs84")
    device_imei = entry.options.get(CONF_DEVICE_IMEI, [])
    update_interval_seconds = entry.options.get(
        CONF_UPDATE_INTERVAL, 300 if webhost == "macless_haystack" else 60
    )
    address_distance = entry.options.get(CONF_UPDATE_ADDRESSDISTANCE, 50)
    addressapi = entry.options.get(CONF_ADDRESSAPI, "none")
    api_key = entry.options.get(CONF_ADDRESSAPI_KEY, "")
    private_key = entry.options.get(CONF_PRIVATE_KEY, "")
    position_distance = entry.options.get(CONF_POSITION_DISTANCE, 0)
    location_key = entry.unique_id
    charge_intervals = _get_charge_intervals(entry, device_imei) if webhost == "tuqiang123.com" else {}

    lv_config = None
    if webhost == "gps_mqtt":
        lv_config = {
            "cutoff_v": float(entry.options.get(CONF_LOW_VOLT_CUTOFF, 0.0)),
            "recover_v": float(entry.options.get(CONF_LOW_VOLT_RECOVER, 0.0)),
            "flymode": bool(entry.options.get(CONF_LOW_VOLT_FLYMODE, False)),
        }

    try:
        module = await async_import_data_fetcher(hass, webhost)
    except (ValueError, ImportError) as e:
        raise ConfigEntryNotReady(str(e))
    data_fetcher_class = module.DataFetcher

    mqtt_manager = None
    if webhost == "gps_mqtt":
        from .gps_mqtt_data_fetcher import SimpleMQTTManager

        mqtt_manager = SimpleMQTTManager(hass.loop, username, password)
        try:
            await mqtt_manager.connect()
        except Exception as e:
            _LOGGER.error("MQTT initial connection failed: %s", e)

    _LOGGER.debug("%s 集成条目中已启用设备 %s", titlename, device_imei)
    if not device_imei:
        _LOGGER.error("%s 配置中未启用任何设备，请进入配置中设置启用的设备唯一编号。", titlename)
        if mqtt_manager:
            await mqtt_manager.stop()
        return False

    coordinator = CloudDataUpdateCoordinator(
        hass,
        entry,
        data_fetcher_class,
        username,
        password,
        webhost,
        gps_conver,
        device_imei,
        location_key,
        update_interval_seconds,
        address_distance,
        addressapi,
        api_key,
        private_key,
        mqtt_manager,
        lv_config,
        position_distance,
        charge_intervals,
        entry.entry_id,
    )

    await coordinator.async_refresh()

    # 配置变更/重载完成后立即向在线的 780EG 推送一次欠压保护阈值
    if webhost == "gps_mqtt" and mqtt_manager and mqtt_manager.is_connected():
        hass.async_create_task(coordinator.async_sync_lv_config(force=True))

    for imei in device_imei:
        if not coordinator.data.get(imei):
            _LOGGER.warning(
                "%s Initial data fetch failed, entities will be created when data becomes available",
                imei,
            )

            async def check_data_and_create_entities(_now):
                _LOGGER.debug("%s entities try to create again", imei)
                await coordinator.async_refresh()
                if coordinator.data.get(imei) and not coordinator._entity_created:
                    await coordinator.ensure_entities_created()

            cancel_timer = async_track_time_interval(
                hass,
                check_data_and_create_entities,
                datetime.timedelta(seconds=60),
            )
            entry.async_on_unload(cancel_timer)
            break

    undo_listener = entry.add_update_listener(update_listener)

    hass.data[DOMAIN][entry.entry_id] = {
        COORDINATOR: coordinator,
        UNDO_UPDATE_LISTENER: undo_listener,
        MQTT_MANAGER: mqtt_manager,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = all(
        await asyncio.gather(
            *[
                hass.config_entries.async_forward_entry_unload(entry, component)
                for component in PLATFORMS
            ]
        )
    )

    entry_data = hass.data[DOMAIN].get(entry.entry_id)
    if entry_data:
        undo = entry_data.get(UNDO_UPDATE_LISTENER)
        if undo:
            undo()

        coordinator = entry_data.get(COORDINATOR)
        if coordinator:
            await coordinator.async_stop()

        mqtt_manager = entry_data.get(MQTT_MANAGER)
        if mqtt_manager:
            _LOGGER.info("Stopping MQTT Manager for entry %s", entry.entry_id)
            await mqtt_manager.stop()

        if unload_ok:
            hass.data[DOMAIN].pop(entry.entry_id, None)

    return unload_ok


async def update_listener(hass: HomeAssistant, entry: ConfigEntry):
    """Update listener with entity creation check."""
    entry_data = hass.data[DOMAIN].get(entry.entry_id)
    if not entry_data:
        return
    coordinator = entry_data[COORDINATOR]

    if coordinator.data and not coordinator._entity_created:
        await coordinator.ensure_entities_created()
    else:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_import_data_fetcher(hass: HomeAssistant, webhost: str):
    """异步导入数据获取模块"""
    module_name = PLATFORM_MODULE_MAP.get(webhost)
    if not module_name:
        raise ValueError(f"Unsupported platform: {webhost}")

    try:
        return await hass.async_add_executor_job(
            lambda: import_module(f".{module_name}", __package__)
        )
    except ImportError as e:
        _LOGGER.error("模块导入失败: %s", e)
        raise


class CloudDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching cloud data API."""

    def __init__(
        self,
        hass,
        entry,
        data_fetcher_class,
        username,
        password,
        webhost,
        gps_conver,
        device_imei,
        location_key,
        update_interval_seconds,
        address_distance,
        addressapi,
        api_key,
        private_key,
        mqtt_manager=None,
        lv_config=None,
        position_distance=0,
        charge_intervals=None,
        entry_id=None,
    ):
        """Initialize."""
        self._hass = hass
        self._webhost = webhost
        self._entry_id = entry_id or entry.entry_id
        update_interval = datetime.timedelta(seconds=int(update_interval_seconds))
        _LOGGER.debug("Data %s, %s will be updated every %s", webhost, device_imei, update_interval)

        try:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=update_interval,
                config_entry=entry,
            )
        except TypeError:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=update_interval,
            )

        self._gps_conver = gps_conver
        self.device_imei = device_imei
        self._location_key = location_key
        self._address_distance = address_distance
        self._addressapi = addressapi
        self._api_key = api_key
        self._private_key = private_key
        self.data = {}
        self._coords = {}
        self._coords_old = {}
        self._address = {}

        self._charge_intervals = charge_intervals or {}
        self._charge_history = {}
        self._charge_history_loaded = False
        self._charge_store = (
            Store(
                hass,
                version=1,
                key=f"{DOMAIN}_charge_stats_{self._entry_id}",
                private=True,
            )
            if webhost == "tuqiang123.com" and self._charge_intervals
            else None
        )

        if mqtt_manager and webhost == "gps_mqtt":
            self._fetcher = data_fetcher_class(
                hass, mqtt_manager, device_imei, location_key, lv_config=lv_config
            )
        elif webhost == "tuqiang123.com":
            self._fetcher = data_fetcher_class(
                hass, username, password, device_imei, location_key, position_distance
            )
        else:
            self._fetcher = data_fetcher_class(hass, username, password, device_imei, location_key)

        self._entity_created = False
        self._retry_count = 0
        self.timeout_second = 120 if webhost in ("macless_haystack", "gps_mqtt") else 30

        if webhost == "gps_mqtt":
            self._fetcher.set_coordinator_update_callback(self.async_handle_external_update)
            self._immediate_update_lock = asyncio.Lock()

    async def async_stop(self):
        """停止底层 fetcher（取消离线巡检并立即落盘）"""
        if hasattr(self._fetcher, "async_stop"):
            await self._fetcher.async_stop()

    async def async_sync_lv_config(self, imei: str | None = None, force: bool = False):
        """主动下发欠压保护配置"""
        if hasattr(self._fetcher, "async_sync_lv_config"):
            await self._fetcher.async_sync_lv_config(imei=imei, force=force)

    async def _enrich_device_entry(self, imei: str, item: dict):
        """统一的坐标系纠偏与逆地理编码"""
        lon = float(item.get("thislon") or 0.0)
        lat = float(item.get("thislat") or 0.0)

        if lon != 0.0 or lat != 0.0:
            if self._gps_conver == "gcj02":
                lon, lat = gcj02towgs84(lon, lat)
                item["thislon"], item["thislat"] = lon, lat
            elif self._gps_conver == "bd09":
                lon, lat = bd09_to_wgs84(lon, lat)
                item["thislon"], item["thislat"] = lon, lat

            self._coords[imei] = [lon, lat]
            if not self._coords_old.get(imei):
                self._coords_old[imei] = [0.0, 0.0]

            if self._addressapi not in ("none", None, ""):
                dist = self.get_distance(
                    self._coords[imei][1],
                    self._coords[imei][0],
                    self._coords_old[imei][1],
                    self._coords_old[imei][0],
                )
                if dist > self._address_distance:
                    self._address[imei] = await self._get_address_frome_api(
                        imei, self._addressapi, self._api_key, self._private_key
                    )
                    _LOGGER.debug("api_get_address: %s", self._address.get(imei))
                item["attrs"]["address"] = self._address.get(imei)
        elif self._address.get(imei):
            item["attrs"]["address"] = self._address.get(imei)

    def charge_tracking_enabled(self, imei):
        """Return whether this device has a configured charging interval."""
        return str(imei) in self._charge_intervals

    async def _async_load_charge_history(self):
        """Load valid persisted voltage peaks once for charging statistics."""
        if self._charge_history_loaded:
            return
        if self._charge_store is None:
            self._charge_history_loaded = True
            return
        try:
            stored = await self._charge_store.async_load() or {}
        except Exception as error:
            _LOGGER.warning("Unable to load charging statistics: %s", error)
            return

        self._charge_history_loaded = True

        devices = stored.get("devices", {}) if isinstance(stored, dict) else {}
        if not isinstance(devices, dict):
            return
        for imei in self._charge_intervals:
            samples = devices.get(imei, [])
            if not isinstance(samples, list):
                continue
            valid_samples = []
            for sample in samples:
                if not isinstance(sample, (list, tuple)) or len(sample) != 3:
                    continue
                try:
                    timestamp, voltage, total_km = (float(value) for value in sample)
                except (TypeError, ValueError):
                    continue
                if all(math.isfinite(value) for value in (timestamp, voltage, total_km)):
                    valid_samples.append([timestamp, voltage, total_km])
            self._charge_history[imei] = sorted(valid_samples, key=lambda sample: sample[0])

    async def _async_save_charge_history(self):
        """Persist only sanitized charging samples in Home Assistant private storage."""
        if self._charge_store is None:
            return
        try:
            await self._charge_store.async_save({"devices": self._charge_history})
        except Exception as error:
            _LOGGER.warning("Unable to save charging statistics: %s", error)

    async def _async_update_charge_statistics(self, data):
        """Add Tuqiang charging statistics using the peak voltage in each interval."""
        if not isinstance(data, dict) or not self._charge_intervals:
            return
        await self._async_load_charge_history()
        now = time.time()
        changed = False

        for imei, days in self._charge_intervals.items():
            tracker = data.get(imei)
            if not isinstance(tracker, dict):
                continue
            attrs = tracker.get("attrs")
            if not isinstance(attrs, dict):
                continue
            try:
                total_km = float(attrs.get("totalKm"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(total_km):
                continue

            samples = self._charge_history.setdefault(imei, [])
            cutoff = now - days * 24 * 60 * 60
            retained_samples = [
                sample for sample in samples if cutoff <= sample[0] <= now
            ]
            if len(retained_samples) != len(samples):
                samples[:] = retained_samples
                changed = True

            # 仅在里程有效(>0)且明显回退时重置历史，避免单次接口返回 0 误清记录
            if total_km > 0 and any(sample[2] > total_km for sample in samples):
                samples.clear()
                changed = True

            try:
                voltage = float(attrs.get("powbatteryvoltage"))
            except (TypeError, ValueError):
                voltage = None
            if voltage is not None and math.isfinite(voltage) and voltage > 0:
                current_hour = int(now // 3600)
                sample_index = next(
                    (
                        index
                        for index, sample in enumerate(samples)
                        if int(sample[0] // 3600) == current_hour
                    ),
                    None,
                )
                if sample_index is None:
                    samples.append([now, voltage, total_km])
                    changed = True
                elif voltage > samples[sample_index][1]:
                    samples[sample_index] = [now, voltage, total_km]
                    changed = True
                if changed:
                    samples.sort(key=lambda sample: sample[0])

            if not samples:
                continue
            baseline = max(samples, key=lambda sample: (sample[1], -sample[0]))

            attrs["charge_duration"] = dt_util.as_local(
                dt_util.utc_from_timestamp(baseline[0])
            ).strftime("%Y-%m-%d %H:%M:%S")
            attrs["charge_distance"] = round(max(0.0, total_km - baseline[2]), 2)

        if changed:
            await self._async_save_charge_history()

    async def async_handle_external_update(self, imei: str, new_device_data: dict):
        """Handle an immediate update pushed from the MQTT data fetcher."""
        _LOGGER.debug("Coordinator received immediate update for device: %s", imei)
        async with self._immediate_update_lock:
            if self.data is None:
                self.data = {}
            self.data[imei] = new_device_data
            await self._enrich_device_entry(imei, self.data[imei])
            self.async_set_updated_data(dict(self.data))

    async def _async_update_data(self):
        """Update data via library."""
        try:
            async with timeout(self.timeout_second):
                data = await self._fetcher.get_data()
                if self._webhost == "tuqiang123.com":
                    await self._async_update_charge_statistics(data)
                _LOGGER.debug("%s update_data: %s", self.device_imei, data)

                if data:
                    for imei in self.device_imei:
                        if data.get(imei):
                            await self._enrich_device_entry(imei, data[imei])
                    self.data = data
                else:
                    _LOGGER.error("%s No data available from API", self.device_imei)

        except (asyncio.TimeoutError, ClientConnectorError) as err:
            self._retry_count += 1
            _LOGGER.warning(
                "[%s] Error communicating with API (retry #%s): %s",
                self.device_imei,
                self._retry_count,
                err,
            )
        except Exception as error:
            self._retry_count += 1
            _LOGGER.error(
                "[%s] Unexpected error updating data (retry #%s): %s",
                self.device_imei,
                self._retry_count,
                error,
                exc_info=True,
            )

        return self.data or {}

    async def ensure_entities_created(self):
        """Ensure entities are created once data is available."""
        if not self._entity_created and self.data:
            self._entity_created = True
            _LOGGER.info("Data now available, triggering entity creation")
            await self.hass.config_entries.async_reload(self._entry_id)

    async def _get_address_frome_api(self, imei, addressapi, api_key, private_key):
        try:
            async with timeout(10):
                if addressapi == "baidu" and api_key:
                    addressdata = await self._hass.async_add_executor_job(
                        self.get_baidu_geocoding,
                        self._coords[imei][1],
                        self._coords[imei][0],
                        api_key,
                        private_key,
                    )
                    if addressdata["status"] == 0:
                        self._coords_old[imei] = self._coords[imei]
                        return (
                            addressdata["result"]["formatted_address"]
                            + addressdata["result"]["sematic_description"]
                        )
                    return addressdata["message"]
                elif addressapi == "gaode" and api_key:
                    gcjdata = wgs84togcj02(self._coords[imei][0], self._coords[imei][1])
                    addressdata = await self._hass.async_add_executor_job(
                        self.get_gaode_geocoding, gcjdata[1], gcjdata[0], api_key, private_key
                    )
                    if addressdata["status"] == "1":
                        self._coords_old[imei] = self._coords[imei]
                        return addressdata["regeocode"]["formatted_address"]
                    return addressdata["info"]
                elif addressapi == "tencent" and api_key:
                    gcjdata = wgs84togcj02(self._coords[imei][0], self._coords[imei][1])
                    addressdata = await self._hass.async_add_executor_job(
                        self.get_tencent_geocoding, gcjdata[1], gcjdata[0], api_key, private_key
                    )
                    if addressdata["status"] == 0:
                        self._coords_old[imei] = self._coords[imei]
                        return addressdata["result"]["formatted_addresses"]["recommend"]
                    return addressdata["message"]
                elif addressapi == "free":
                    gcjdata = wgs84togcj02(self._coords[imei][0], self._coords[imei][1])
                    bddata = gcj02_to_bd09(gcjdata[0], gcjdata[1])
                    addressdata = await self._hass.async_add_executor_job(
                        self.get_free_geocoding, bddata[1], bddata[0]
                    )
                    if addressdata["status"] == "OK":
                        self._coords_old[imei] = self._coords[imei]
                        return addressdata["result"]["formatted_address"]
                    return "free接口返回错误"
                return ""
        except ClientConnectorError as error:
            return f"连接错误: {error}"
        except asyncio.TimeoutError:
            return "获取数据超时 (10秒)"
        except Exception as e:
            return f"未知错误: {repr(e)}"

    def get_data(self, url):
        json_text = requests.get(url, timeout=8).content.decode("utf-8")
        json_text = re.sub(r"\\", "", json_text)
        json_text = re.sub(r'"{', "{", json_text)
        json_text = re.sub(r'}"', "}", json_text)
        return json.loads(json_text)

    def get_free_geocoding(self, lat, lng):
        api_url = "https://api.map.baidu.com/geocoder"
        location = f"{lat:.6f},{lng:.6f}"
        return self.get_data(f"{api_url}?&output=json&location={location}")

    def get_tencent_geocoding(self, lat, lng, api_key, private_key):
        api_url = "https://apis.map.qq.com/ws/geocoder/v1/"
        location = f"{lat:.6f},{lng:.6f}"
        sig = ""
        if private_key:
            params = f"/ws/geocoder/v1/?get_poi=1&key={api_key}&location={location}&output=json"
            sig = self.tencent_sk(params, private_key)
        return self.get_data(
            f"{api_url}?key={api_key}&output=json&get_poi=1&location={location}&sig={sig}"
        )

    def get_baidu_geocoding(self, lat, lng, api_key, private_key):
        api_url = "https://api.map.baidu.com/reverse_geocoding/v3/"
        location = f"{lat:.6f},{lng:.6f}"
        sn = ""
        if private_key:
            params = f"/reverse_geocoding/v3/?ak={api_key}&output=json&coordtype=wgs84ll&extensions_poi=1&location={location}"
            sn = self.baidu_sn(params, private_key)
        return self.get_data(
            f"{api_url}?ak={api_key}&output=json&coordtype=wgs84ll&extensions_poi=1&location={location}&sn={sn}"
        )

    def get_gaode_geocoding(self, lat, lng, api_key, private_key):
        api_url = "https://restapi.amap.com/v3/geocode/regeo"
        location = f"{lng:.6f},{lat:.6f}"
        sig = ""
        if private_key:
            params = {"key": api_key, "output": "json", "extensions": "base", "location": location}
            sig = self.generate_signature(params, private_key)
        return self.get_data(
            f"{api_url}?key={api_key}&output=json&extensions=base&location={location}&sig={sig}"
        )

    def generate_signature(self, params, private_key):
        sorted_params = sorted(params.items(), key=lambda x: x[0])
        param_str = "&".join([f"{key}={value}" for key, value in sorted_params]) + private_key
        return hashlib.md5(param_str.encode()).hexdigest()

    def baidu_sn(self, params, private_key):
        param_str = urllib.parse.quote(params, safe="/:=&?#+!$,;'@()*[]") + private_key
        return hashlib.md5(urllib.parse.quote_plus(param_str).encode()).hexdigest()

    def tencent_sk(self, params, private_key):
        return hashlib.md5((params + private_key).encode()).hexdigest()

    def get_distance(self, lat1, lng1, lat2, lng2):
        earth_radius = 6378.137
        rad_lat1 = math.radians(lat1)
        rad_lat2 = math.radians(lat2)
        a = rad_lat1 - rad_lat2
        b = math.radians(lng1) - math.radians(lng2)
        h = math.sin(a / 2) ** 2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(b / 2) ** 2
        h = min(1.0, max(0.0, h))
        return 2 * math.asin(math.sqrt(h)) * earth_radius * 1000.0
