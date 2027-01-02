"""Constants for cloud gps."""
DOMAIN = "cloud_gps"

REQUIRED_FILES = [
    "const.py",
    "manifest.json",
    "device_tracker.py",
    "config_flow.py",
    "translations/en.json",
    "translations/zh-Hans.json",
]
VERSION = "2027.1.4"
ISSUE_URL = "https://github.com/dscao/cloud_gps/issues"

STARTUP = """
-------------------------------------------------------------------
{name}
Version: {version}
This is a custom component
If you have any issues with this you need to open an issue here:
{issueurl}
-------------------------------------------------------------------
"""

from homeassistant.const import (
    ATTR_DEVICE_CLASS,
)

ATTR_ICON = "icon"
ATTR_LABEL = "label"
MANUFACTURER = "云平台"
NAME = "云平台GPS"

CONF_WEB_HOST = "webhost"

CONF_DEVICES = "devices"
CONF_DEVICE_IMEI = "device_imei"
CONF_GPS_CONVER = "gps_conver"
CONF_ATTR_SHOW = "attr_show"
CONF_UPDATE_INTERVAL = "update_interval_seconds"
CONF_SENSORS = "sensors"
CONF_SWITCHS = "switchs"
CONF_BUTTONS = "buttons"
CONF_MAP_GCJ_LAT = "map_gcj_lat"
CONF_MAP_GCJ_LNG = "map_gcj_lng"
CONF_MAP_BD_LAT = "map_bd_lat"
CONF_MAP_BD_LNG = "map_bd_lng"
CONF_UPDATE_ADDRESSDISTANCE = "address_distance"
CONF_POSITION_DISTANCE = "position_distance"
CHARGE_INTERVAL_PREFIX = "charge_interval_"
CONF_CHARGE_FULL_VOLTAGE = "charge_full_voltage"
CHARGE_FULL_VOLTAGE_PREFIX = "charge_full_voltage_"
CHARGE_STATS_PLATFORMS = ("tuqiang123.com", "gps_mqtt")
CONF_ADDRESSAPI = "addressapi"
CONF_ADDRESSAPI_KEY = "api_key"
CONF_PRIVATE_KEY = "private_key"
CONF_WITH_MAP_CARD = "with_map_card"

# gps_mqtt 多电压欠压保护配置
CONF_LOW_VOLT_CUTOFF = "low_volt_cutoff"
CONF_LOW_VOLT_RECOVER = "low_volt_recover"
CONF_LOW_VOLT_FLYMODE = "low_volt_flymode"

COORDINATOR = "coordinator"
UNDO_UPDATE_LISTENER = "undo_update_listener"

MQTT_MANAGER = "mqtt_manager"

PWD_NOT_CHANGED = "__**password_not_changed**__"

KEY_ADDRESS = "address"
KEY_QUERYTIME = "querytime"
KEY_PARKING_TIME = "parkingtime"
KEY_LASTSTOPTIME = "laststoptime"
KEY_LASTRUNTIME = "lastruntime"
KEY_LASTONLINETIME = "lastonlinetime"
KEY_LASTOFFLINETIME = "lastofflinetime"
KEY_LASTSEEN = "lastseen"
KEY_SPEED = "speed"
KEY_TOTALKM = "totalkm"
KEY_STATUS = "status"
KEY_ACC = "acc"
KEY_RUNORSTOP = "runorstop"
KEY_SHAKE = "shake"
KEY_BATTERY = "powbattery"
KEY_BATTERY_STATUS = "battery_status"
KEY_SLEEP_MODE = "sleep_mode"
KEY_LOW_VOLTAGE = "low_voltage"
KEY_OFFLINE_REASON = "offline_reason"
KEY_TODAY_DIS = "today_dis"
KEY_YESTERDAY_DIS = "yesterday_dis"
KEY_MONTH_DIS = "month_dis"
KEY_YEAR_DIS = "year_dis"
KEY_CHARGE_DURATION = "charge_duration"
KEY_CHARGE_DISTANCE = "charge_distance"
KEY_OPENSEAT = "openseat"
