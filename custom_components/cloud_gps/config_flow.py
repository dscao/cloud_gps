"""Adds config flow for cloud."""
import logging
import json
import time
import requests
import hashlib
import base64
import paho.mqtt.client as mqtt
from homeassistant.const import CONF_NAME, CONF_USERNAME, CONF_PASSWORD
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
from collections import OrderedDict
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.util import slugify
import voluptuous as vol

from .const import (
    CONF_GPS_CONVER,
    CONF_UPDATE_INTERVAL,
    CONF_ATTR_SHOW,
    PWD_NOT_CHANGED,
    DOMAIN,
    CONF_WEB_HOST,
    CONF_DEVICES,
    CONF_DEVICE_IMEI,
    CONF_SENSORS,
    CONF_SWITCHS,
    CONF_BUTTONS,
    CONF_LOW_VOLT_CUTOFF,
    CONF_LOW_VOLT_RECOVER,
    CONF_LOW_VOLT_FLYMODE,
    KEY_PARKING_TIME,
    KEY_LASTSTOPTIME,
    KEY_LASTRUNTIME,
    KEY_LASTONLINETIME,
    KEY_LASTOFFLINETIME,
    KEY_LASTSEEN,
    KEY_ADDRESS,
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
    CONF_UPDATE_ADDRESSDISTANCE,
    CONF_POSITION_DISTANCE,
    CHARGE_INTERVAL_PREFIX,
    CONF_CHARGE_FULL_VOLTAGE,
    CHARGE_FULL_VOLTAGE_PREFIX,
    CHARGE_STATS_PLATFORMS,
    CONF_ADDRESSAPI,
    CONF_ADDRESSAPI_KEY,
    CONF_PRIVATE_KEY,
    CONF_WITH_MAP_CARD,
    KEY_TODAY_DIS,
    KEY_YESTERDAY_DIS,
    KEY_MONTH_DIS,
    KEY_YEAR_DIS,
    KEY_CHARGE_DURATION,
    KEY_CHARGE_DISTANCE,
)

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36'
USER_AGENT_CMOBD = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_1_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.43(0x18002b2d) NetType/4G Language/zh_CN'
USER_AGENT_NIU = 'manager/4.6.48 (android; IN2020 11);lang=zh-CN;clientIdentifier=Domestic;timezone=Asia/Shanghai;model=IN2020;deviceName=IN2020;ostype=android'
USER_AGENT_GOODDRIVER = 'gooddriver/7.9.1 CFNetwork/1410.0.3 Darwin/22.6.0'

WEBHOST = {
    "tuqiang123.com": "途强在线",
    "tuqiang.net": "途强物联",
    "gooddriver.cn": "优驾盒子联网版",
    "niu.com": "小牛电动车（暂未调试）",
    "cmobd.com": "中移行车卫士（*密码填写token）",
    "hellobike.com": "哈啰智能芯（*密码填写token）",
    "auto.amap.com": "高德车机版（*密码直接粘贴完整抓包Raw文本）",
    "macless_haystack": "macless_haystack（*用户名填写 服务器Url，密码填写Key Json）",
    "gps_mqtt": "gps_mqtt（*用户名填写 mqtt服务器 server||user||password||client_id，密码填写mqtt主题）",
}

API_HOST_TUQIANG123 = "https://www.tuqiang123.com"
API_HOST_TUQIANGNET = "https://www.tuqiang.net"
API_HOST_TOKEN_GOODDRIVER = "https://ssl.gooddriver.cn"
API_URL_GOODDRIVER = "http://restcore.gooddriver.cn/API/Values/HudDeviceDetail/"
API_HOST_TOKEN_NIU = "https://account.niu.com"
API_URL_NIU = "https://app-api.niu.com"
API_URL_CMOBD = "https://lsapp.cmobd.com/v360/iovsaas"
API_URL_HELLOBIKE = "https://a.hellobike.com/evehicle/api"
API_URL_AUTOAMAP = "http://ts.amap.com/ws/tservice/internal/link/mobile/get?ent=2&in="

_LOGGER = logging.getLogger(__name__)


def parse_raw_http_to_amap_pwd(raw_http_text: str) -> str:
    """解析 HTTP Raw 报文，无损提取完整路径、所有 Header 和 Body，保存为 JSON"""
    if not raw_http_text:
        return ""

    raw_http_text = raw_http_text.lstrip()

    if "\r\n\r\n" in raw_http_text:
        header_block, body_block = raw_http_text.split("\r\n\r\n", 1)
    elif "\n\n" in raw_http_text:
        header_block, body_block = raw_http_text.split("\n\n", 1)
    else:
        header_block = raw_http_text
        body_block = ""

    lines = header_block.strip().split("\n")
    if not lines:
        return ""

    request_line = lines[0].strip()

    url_path = ""
    if " " in request_line:
        url_path = request_line.split(" ")[1]

    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, val = line.split(":", 1)
            headers[key.strip()] = val.strip()

    raw_payload = body_block.strip()

    data = {
        "url_path": url_path,
        "headers": headers,
        "body": raw_payload,
    }
    return json.dumps(data)


def _create_mqtt_client(client_id: str):
    """兼容 paho-mqtt 1.x 与 2.x"""
    try:
        return mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION1,
            client_id=client_id,
        )
    except AttributeError:
        return mqtt.Client(client_id=client_id)


@config_entries.HANDLERS.register(DOMAIN)
class FlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return OptionsFlow(config_entry)

    def __init__(self):
        """Initialize."""
        self._errors = {}
        self.session = requests.session()
        self.userid = None
        self.usertype = None
        self.cloudpgs_token = None

    def __encode(self, code):
        en_code = ""
        for s in code:
            en_code = en_code + str(ord(s)) + "|"
        return en_code[:-1]

    def md5_hash(self, text):
        md5 = hashlib.md5()
        md5.update(text.encode("utf-8"))
        return md5.hexdigest()

    def _login_tuqiang123(self, username, password):
        p_data = {
            "ver": "1",
            "method": "login",
            "account": username,
            "password": self.__encode(password),
            "language": "zh",
        }
        url = API_HOST_TUQIANG123 + "/api/regdc"
        response = self.session.post(url, data=p_data)
        verurl = API_HOST_TUQIANG123 + "/api/regdc?ver=1&method=getAuthWay&account=" + username
        resver = self.session.get(verurl)
        _LOGGER.debug(resver.json())
        if not resver.json().get("data") == "":
            msg = "账号开户了" + resver.json().get("data") + "登录二次认证，请关闭二次验证后再尝试！"
            return {"msg": msg}
        _LOGGER.info(response.json())
        if response.json()["code"] == 0:
            url = API_HOST_TUQIANG123 + "/customer/getProviderList"
            resp = self.session.post(url, data=None).json()
            self.userid = resp["data"]["user"]["userId"]
            self.usertype = resp["data"]["user"]["type"]
        return response.json()

    def _devicelist_tuqiang123(self):
        url = API_HOST_TUQIANG123 + "/device/list"
        p_data = {
            "dateType": "activation",
            "equipment.userId": self.userid,
        }
        return self.session.post(url, data=p_data).json()

    def _login_tuqiangnet(self, username, password):
        p_data = {
            "timeZone": "28800",
            "token": "",
            "userName": username,
            "password": password,
            "lang": "zh",
        }
        url = API_HOST_TUQIANGNET + "/loginVerification"
        response = self.session.post(url, data=p_data)
        if response.json()["code"] == 0:
            _LOGGER.info(response.json())
            self.cloudpgs_token = response.json()["data"]["token"]
        return response.json()

    def _devicelist_tuqiangnet(self):
        url = API_HOST_TUQIANGNET + "/device/getDeviceList"
        p_data = {
            "token": self.cloudpgs_token,
            "userId": self.userid,
        }
        return self.session.post(url, data=p_data).json()

    def _login_gooddriver(self, username, password):
        p_data = {
            "U_ACCOUNT": username,
            "U_PASSWORD": self.md5_hash(password),
        }
        url = API_HOST_TOKEN_GOODDRIVER + "/UserServices/Login2018"
        return self.session.post(url, data=json.dumps(p_data)).json()

    def _devicelist_cmobd(self, token):
        p_data = {
            "cmd": "userVehicles",
            "ver": 1,
            "token": token,
            "pageNo": 0,
            "pageSize": 10,
        }
        return self.session.post(API_URL_CMOBD, data=p_data).json()

    def _get_cmobd_tracker(self, token, vehicleid):
        p_data = {
            "cmd": "weappVehicleRunStatus",
            "ver": 1,
            "token": token,
            "vehicleId": vehicleid,
            "isNeedGps": "1",
            "gpsStartTime": "",
        }
        return self.session.post(API_URL_CMOBD, data=p_data).json()

    def _get_niu_token(self, username, password):
        """获取小牛 Token (V3 接口)"""
        url = API_HOST_TOKEN_NIU + "/app/v3/passport/login"
        md5 = hashlib.md5(password.encode("utf-8")).hexdigest()
        data = {
            "account": username,
            "password": md5,
            "grant_type": "password",
            "scope": "base",
            "app_id": "niu_ktdrr960",
        }
        headers = {
            "User-Agent": "manager/4.6.48 (android; IN2020 11);lang=zh-CN",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        try:
            r = self.session.post(url, data=data, headers=headers, timeout=10)
            r.raise_for_status()
        except Exception as e:
            _LOGGER.error("NIU Login Error: %s", e)
            return {"status": -1, "desc": "网络请求失败，可能用户名或密码不正确"}

        try:
            return r.json()
        except json.JSONDecodeError:
            return {"status": -1, "desc": "解析响应失败"}

    def _get_niu_vehicles_info(self, token):
        """获取小牛车辆列表"""
        url = API_URL_NIU + "/v3/motoinfo/list"
        headers = {
            "token": token,
            "User-Agent": "manager/4.6.48 (android; IN2020 11);lang=zh-CN",
        }
        try:
            r = self.session.get(url, headers=headers, timeout=10)
            r.raise_for_status()
        except Exception as e:
            _LOGGER.error("NIU Get Vehicle List Error: %s", e)
            return {"status": -1, "desc": "获取车辆列表失败"}

        try:
            return r.json()
        except json.JSONDecodeError:
            return {"status": -1, "desc": "解析车辆列表失败"}

    def _devicelist_hellobike(self, token):
        url = API_URL_HELLOBIKE + "?rent.user.getUseBikePagePrimeInfoV3"
        p_data = {
            "token": token,
            "action": "rent.user.getUseBikePagePrimeInfoV3",
        }
        return self.session.post(url, data=json.dumps(p_data)).json()

    def _get_hellobike_tracker(self, token, bikeNo):
        url = API_URL_HELLOBIKE + "?rent.order.getRentBikeStatus"
        p_data = {
            "bikeNo": bikeNo,
            "token": token,
            "action": "rent.order.getRentBikeStatus",
        }
        return self.session.post(url, data=json.dumps(p_data)).json()

    def _devicelist_autoamap(self, token):
        try:
            req_data = json.loads(token)
            url = "http://ts.amap.com" + req_data.get("url_path", "")
            headers = req_data.get("headers", {})
            p_data = req_data.get("body", "").encode("utf-8")

            for key in ["Content-Length", "content-length", "Host", "host", "Accept-Encoding"]:
                headers.pop(key, None)

            return self.session.post(url, headers=headers, data=p_data).json()
        except (json.JSONDecodeError, TypeError):
            url = str.format(API_URL_AUTOAMAP + token.split("||")[0])
            p_data = token.split("||")[2]
            return self.session.post(url, data=p_data).json()

    def _test_macless_haystack(self, url, username, password):
        auth_header = self.basic_auth(username, password)
        headers = {"authorization": auth_header}
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            resp.raise_for_status()
        except requests.exceptions.ConnectionError as e:
            return {"success": False, "error": f"连接错误：{e}"}
        except requests.exceptions.Timeout as e:
            return {"success": False, "error": f"请求超时：{e}"}
        except requests.exceptions.HTTPError as e:
            return {"success": False, "error": f"HTTP 错误：状态码 {e.response.status_code}, 原因：{e}"}
        except requests.exceptions.RequestException as e:
            return {"success": False, "error": f"请求失败：{e}"}
        return {"success": True, "response": resp}

    def basic_auth(self, username, password):
        userpass = f"{username}:{password}"
        encoded_credentials = base64.b64encode(userpass.encode("utf-8")).decode("utf-8")
        return "Basic " + encoded_credentials

    def test_mqtt_connection(self, server, port, username, password, mqtt_clientid=None, use_ssl=False):
        """测试 MQTT 服务器连接"""
        result = {"success": False, "error": ""}
        connected = False

        def on_connect(client, userdata, flags, rc):
            nonlocal connected
            if rc == 0:
                connected = True
            else:
                result["error"] = f"Connection failed with code {rc}"

        client_id_prefix = slugify(username) if username else "ha_mqtt"
        client_id = mqtt_clientid or f"{client_id_prefix}_{int(time.time())}"

        client = _create_mqtt_client(client_id)
        client.on_connect = on_connect

        if username not in (None, "", "None") and password is not None:
            client.username_pw_set(username, password)

        if use_ssl:
            client.tls_set()
            client.tls_insecure_set(True)

        try:
            client.connect(server, port, 5)
            client.loop_start()

            for _ in range(10):
                if connected:
                    result["success"] = True
                    break
                time.sleep(0.5)
            else:
                if not result["error"]:
                    result["error"] = "Connection timed out"
        except Exception as e:
            result["error"] = str(e)
        finally:
            try:
                client.loop_stop()
                client.disconnect()
            except Exception:
                pass

        return result

    def parse_mqtt_server(self, server_str):
        """解析 MQTT 服务器地址，支持 host:port 格式"""
        use_ssl = False
        if server_str.startswith("ssl://"):
            use_ssl = True
            server_str = server_str[6:]
        elif server_str.startswith("tcp://"):
            server_str = server_str[6:]

        if ":" in server_str:
            host, port = server_str.split(":", 1)
            return host, int(port), use_ssl
        return server_str, 8883 if use_ssl else 1883, use_ssl

    async def async_step_user(self, user_input=None):
        self._errors = {}
        if user_input is not None:
            existing = await self._check_existing(user_input[CONF_NAME])
            if existing:
                return self.async_abort(reason="already_configured")

            config_data = {}
            username = user_input[CONF_USERNAME]
            password = user_input[CONF_PASSWORD]
            webhost = user_input[CONF_WEB_HOST]
            devices = []

            if webhost == "tuqiang.net":
                self.session.headers = {"User-Agent": USER_AGENT}
                status = await self.hass.async_add_executor_job(self._login_tuqiangnet, username, password)
                if status.get("code") == 0:
                    deviceslist_data = await self.hass.async_add_executor_job(self._devicelist_tuqiangnet)
                    if deviceslist_data.get("code") == 0:
                        for deviceslist in deviceslist_data["data"]:
                            devices.append(str(deviceslist["imei"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = status.get("msg")

            elif webhost == "tuqiang123.com":
                self.session.headers = {"User-Agent": USER_AGENT}
                status = await self.hass.async_add_executor_job(self._login_tuqiang123, username, password)
                if status.get("code") == 0:
                    deviceslist_data = await self.hass.async_add_executor_job(self._devicelist_tuqiang123)
                    if deviceslist_data.get("code") == 0:
                        for deviceslist in deviceslist_data["data"]["result"]:
                            devices.append(str(deviceslist["equipmentDetail"]["imei"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = status.get("msg")

            elif webhost == "gooddriver.cn":
                self.session.headers = {
                    "User-Agent": USER_AGENT_GOODDRIVER,
                    "SDF": "6928FAA6-B970-F5A5-85F0-73D4299D99A8",
                    "Content-Type": "application/x-www-form-urlencoded",
                }
                self.session.verify = True
                status = await self.hass.async_add_executor_job(self._login_gooddriver, username, password)
                if status.get("ERROR_CODE") == 0:
                    for deviceslist in status["MESSAGE"]["USER_VEHICLEs"]:
                        url = API_URL_GOODDRIVER + str(deviceslist["UV_ID"])
                        resp = await self.hass.async_add_executor_job(self.session.get, url)
                        if resp.json()["ERROR_CODE"] == 0:
                            devices.append(str(deviceslist["UV_ID"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = status.get("ERROR_MESSAGE")

            elif webhost == "niu.com":
                self.session.headers.update({
                    "User-Agent": "manager/4.6.48 (android; IN2020 11);lang=zh-CN",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                })
                self.session.verify = True

                tokendata = await self.hass.async_add_executor_job(self._get_niu_token, username, password)
                if not tokendata or tokendata.get("status") != 0:
                    self._errors["base"] = tokendata.get("desc", "登录失败，请检查账号或密码")
                    return await self._show_config_form(user_input)

                try:
                    token = tokendata["data"]["token"]["access_token"]
                except (KeyError, TypeError):
                    self._errors["base"] = "登录成功但返回数据异常(无法获取Token)"
                    return await self._show_config_form(user_input)

                if token:
                    devicelistinfo = await self.hass.async_add_executor_job(self._get_niu_vehicles_info, token)
                    if not devicelistinfo or devicelistinfo.get("status") != 0:
                        self._errors["base"] = devicelistinfo.get("desc", "获取车辆列表失败")
                        return await self._show_config_form(user_input)

                    if "data" in devicelistinfo and "items" in devicelistinfo["data"]:
                        deviceslist_data = devicelistinfo["data"]["items"]
                        if not deviceslist_data:
                            self._errors["base"] = "该账号下未发现小牛电动车"
                            return await self._show_config_form(user_input)

                        for deviceslist in deviceslist_data:
                            devices.append(str(deviceslist["sn_id"]))

                        await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                        self._abort_if_unique_id_configured()

                        config_data[CONF_USERNAME] = username
                        config_data[CONF_PASSWORD] = password
                        config_data[CONF_DEVICES] = devices
                        config_data[CONF_WEB_HOST] = webhost
                        return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                    else:
                        self._errors["base"] = "获取到的车辆数据格式不正确"
                else:
                    self._errors["base"] = "Token 获取失败"

            elif webhost == "cmobd.com":
                self.session.headers = {
                    "Host": "lsapp.cmobd.com",
                    "agent": "Lushang/5.0.0",
                    "Cookie": "node-ls-api=" + password,
                    "content-type": "application/json",
                    "User-Agent": USER_AGENT_CMOBD,
                    "Referer": "https://servicewechat.com/wx351871af12293380/31/page-frame.html",
                }
                self.session.verify = True
                status = await self.hass.async_add_executor_job(self._devicelist_cmobd, password)
                if status.get("result") != 0:
                    self._errors["base"] = status.get("note")
                    return await self._show_config_form(user_input)
                if status:
                    for deviceslist in status.get("dataList", []):
                        resp = await self.hass.async_add_executor_job(self._get_cmobd_tracker, password, str(deviceslist["vehicleID"]))
                        if resp["result"] == 0:
                            devices.append(str(deviceslist["vehicleID"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = "communication"

            elif webhost == "hellobike.com":
                self.session.headers = {
                    "content_type": "text/plain;charset=utf-8",
                    "Accept": "application/json, text/plain, */*",
                }
                self.session.verify = True
                status = await self.hass.async_add_executor_job(self._devicelist_hellobike, password)
                if status.get("code") != 0:
                    self._errors["base"] = status.get("msg")

                if (status.get("data") or {}).get("userBikeList"):
                    for deviceslist in status["data"]["userBikeList"]:
                        resp = await self.hass.async_add_executor_job(self._get_hellobike_tracker, password, str(deviceslist["bikeNo"]))
                        if resp["code"] == 0:
                            devices.append(str(deviceslist["bikeNo"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = "communication"

            elif webhost == "auto.amap.com":
                raw_text = user_input[CONF_PASSWORD]
                if "{" in raw_text and '"url_path"' in raw_text:
                    formatted_password = raw_text
                elif "HTTP/" in raw_text or "POST " in raw_text or "GET " in raw_text:
                    formatted_password = parse_raw_http_to_amap_pwd(raw_text)
                else:
                    formatted_password = raw_text

                status = await self.hass.async_add_executor_job(self._devicelist_autoamap, formatted_password)
                if status.get("result") != "true":
                    self._errors["base"] = status.get("message", "API 拒绝或签名失败")
                    return await self._show_config_form(user_input)

                if status.get("data") and status["data"].get("carLinkInfoList"):
                    for deviceslist in status["data"]["carLinkInfoList"]:
                        devices.append(str(deviceslist["tid"]))

                    await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_USERNAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                    self._abort_if_unique_id_configured()

                    config_data[CONF_USERNAME] = username
                    config_data[CONF_PASSWORD] = formatted_password
                    config_data[CONF_DEVICES] = devices
                    config_data[CONF_WEB_HOST] = webhost
                    return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)
                else:
                    self._errors["base"] = "communication"

            elif webhost == "macless_haystack":
                if username.find("||") == -1:
                    username = username + "||0||0"
                status = await self.hass.async_add_executor_job(
                    self._test_macless_haystack,
                    username.split("||")[0],
                    username.split("||")[1],
                    username.split("||")[2],
                )
                if status.get("success") is False:
                    self._errors["base"] = status.get("error")
                    return await self._show_config_form(user_input)

                if status.get("response").text != "Nothing to see here.":
                    self._errors["base"] = "服务器参数不正确，返回的值提示服务器不正确。" + status.get("error", "")
                    return await self._show_config_form(user_input)

                try:
                    json_data = json.loads(password)
                except Exception:
                    self._errors["base"] = "密码中填写的json数据解析错误。"
                    return await self._show_config_form(user_input)
                if not isinstance(json_data, list):
                    self._errors["base"] = "密码中填写的json数据格式不正确。"
                    return await self._show_config_form(user_input)

                for deviceslist in json_data:
                    devices.append(str(deviceslist["id"]))

                await self.async_set_unique_id(f"cloudpgs-{user_input[CONF_NAME]}-{user_input[CONF_WEB_HOST]}".replace(".", "_"))
                self._abort_if_unique_id_configured()

                config_data[CONF_USERNAME] = username
                config_data[CONF_PASSWORD] = password
                config_data[CONF_DEVICES] = devices
                config_data[CONF_WEB_HOST] = webhost
                return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)

            elif webhost == "gps_mqtt":
                if "||" not in username:
                    self._errors["base"] = "mqtt服务器格式不正确，请按 server||username||password||clientID 格式，最后的||clientID可以省略"
                    return await self._show_config_form(user_input)

                mqtt_parts = username.split("||")
                if len(mqtt_parts) < 3:
                    self._errors["base"] = "mqtt服务器格式不正确，请按 server||username||password||clientID 格式，最后的||clientID可以省略"
                    return await self._show_config_form(user_input)

                server_str = mqtt_parts[0]
                mqtt_username = mqtt_parts[1]
                mqtt_password = mqtt_parts[2]
                mqtt_clientid = mqtt_parts[3] if len(mqtt_parts) >= 4 and mqtt_parts[3] else None

                server, port, use_ssl = self.parse_mqtt_server(server_str)

                connection_test = await self.hass.async_add_executor_job(
                    self.test_mqtt_connection,
                    server,
                    port,
                    mqtt_username,
                    mqtt_password,
                    mqtt_clientid,
                    use_ssl,
                )

                if not connection_test["success"]:
                    _LOGGER.error("MQTT 连接失败: %s", connection_test["error"])
                    self._errors["base"] = f"MQTT 连接失败: {connection_test['error']}"
                    return await self._show_config_form(user_input)

                topic = user_input[CONF_PASSWORD]
                if not topic or not topic.strip():
                    self._errors["base"] = "主题不能为空"
                    return await self._show_config_form(user_input)

                devices.append(topic)

                await self.async_set_unique_id(
                    f"cloudpgs-{server}-{user_input[CONF_PASSWORD]}".replace(".", "_").replace("/", "_").replace(" ", "")
                )
                self._abort_if_unique_id_configured()

                config_data[CONF_USERNAME] = username
                config_data[CONF_PASSWORD] = password
                config_data[CONF_DEVICES] = devices
                config_data[CONF_WEB_HOST] = webhost
                return self.async_create_entry(title=user_input[CONF_NAME], data=config_data)

            else:
                self._errors["base"] = "未选择有效平台"

            return await self._show_config_form(user_input)

        return await self._show_config_form(user_input)

    async def _show_config_form(self, user_input):
        device_name = "平台名称GPS"
        data_schema = OrderedDict()
        data_schema[vol.Required(CONF_NAME, default=device_name)] = str
        data_schema[vol.Required(CONF_USERNAME, default="")] = str
        data_schema[vol.Required(CONF_PASSWORD, default="")] = TextSelector(TextSelectorConfig(multiline=True))
        data_schema[vol.Required(CONF_WEB_HOST, default="")] = vol.All(str, vol.In(WEBHOST))

        return self.async_show_form(
            step_id="user", data_schema=vol.Schema(data_schema), errors=self._errors
        )

    async def _check_existing(self, host):
        for entry in self._async_current_entries():
            if host == entry.data.get(CONF_NAME):
                return True


CHARGE_TARGET_IMEI = "charge_target_imei"
CHARGE_FIELD_INTERVAL = "charge_interval"
CHARGE_FIELD_FULL_VOLTAGE = "charge_full_voltage"
CHARGE_FIELD_CONTINUE = "continue_other"
CHARGE_DONE_SENTINEL = "__save_and_exit__"


class OptionsFlow(config_entries.OptionsFlow):
    """Config flow options for cloud."""

    def __init__(self, config_entry):
        """Initialize cloud options flow."""
        self._conf_app_id: str | None = None
        self._config = dict(config_entry.data)
        self._options = dict(config_entry.options)
        self._selected_imei: str | None = None
        self._charge_modified: bool = False
        self._errors: dict[str, str] = {}

    def _is_zh_language(self) -> bool:
        lang = str(getattr(getattr(self.hass, "config", None), "language", "zh-Hans") or "zh-Hans").lower()
        return lang.startswith("zh")

    def _get_charge_devices(self) -> list[str]:
        devices = self.config_entry.data.get(CONF_DEVICES, [])
        if not devices:
            devices = self._options.get(CONF_DEVICE_IMEI, [])
        return [str(d) for d in devices if str(d).strip()]

    def _get_device_charge_interval(self, imei: str) -> int:
        raw = self._options.get(
            CHARGE_INTERVAL_PREFIX + imei,
            self._config.get(CHARGE_INTERVAL_PREFIX + imei, 0),
        )
        if isinstance(raw, bool):
            return 0
        try:
            days = int(raw)
        except (TypeError, ValueError):
            return 0
        return days if 0 < days <= 365 else 0

    def _get_device_charge_full_voltage(self, imei: str) -> float:
        key = CHARGE_FULL_VOLTAGE_PREFIX + imei
        if key in self._options:
            raw = self._options.get(key, 0.0)
        elif key in self._config:
            raw = self._config.get(key, 0.0)
        else:
            raw = self._options.get(CONF_CHARGE_FULL_VOLTAGE, 0.0)
        if isinstance(raw, bool):
            return 0.0
        try:
            val = float(raw or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if val <= 0.0:
            return 0.0
        return round(min(val, 160.0), 2)

    def _format_charge_device_label(self, imei: str) -> str:
        days = self._get_device_charge_interval(imei)
        full_v = self._get_device_charge_full_voltage(imei)
        enabled_list = [str(d) for d in self._options.get(CONF_DEVICE_IMEI, [])]
        is_enabled = (not enabled_list) or (imei in enabled_list)

        if self._is_zh_language():
            status_prefix = "" if is_enabled else "[未启用] "
            if days <= 0:
                return f"{status_prefix}{imei}（未开启充电统计 / 燃油车）"
            if full_v > 0:
                return f"{status_prefix}{imei}（周期: {days}天 | 满电阈值: {full_v}V）"
            return f"{status_prefix}{imei}（周期: {days}天 | 自动峰值模式）"

        status_prefix = "" if is_enabled else "[Disabled] "
        if days <= 0:
            return f"{status_prefix}{imei} (Off / Fuel vehicle)"
        if full_v > 0:
            return f"{status_prefix}{imei} (Interval: {days}d | Full: {full_v}V)"
        return f"{status_prefix}{imei} (Interval: {days}d | Auto peak mode)"

    async def async_step_init(self, user_input=None):
        """Manage the options: show menu for platforms supporting per-IMEI charging stats."""
        webhost = self.config_entry.data.get(CONF_WEB_HOST)
        if webhost in CHARGE_STATS_PLATFORMS and self._get_charge_devices():
            return self.async_show_menu(
                step_id="init",
                menu_options=["user", "charge_select"],
            )
        return await self.async_step_user()

    async def async_step_charge_select(self, user_input=None):
        """Select which IMEI device to configure charging statistics for."""
        self._errors = {}
        devices = self._get_charge_devices()
        if not devices:
            return await self.async_step_user()

        # 单设备（如常见单车 gps_mqtt 或单台途强）直接跳过选择页进入配置
        if len(devices) == 1 and not self._charge_modified:
            self._selected_imei = devices[0]
            return await self.async_step_charge_config()

        if user_input is not None:
            selected = str(user_input.get(CHARGE_TARGET_IMEI, ""))
            if selected == CHARGE_DONE_SENTINEL:
                return self.async_create_entry(title="", data=self._options)
            if selected in devices:
                self._selected_imei = selected
                return await self.async_step_charge_config()
            self._errors["base"] = "invalid_device"

        options = [
            {"value": imei, "label": self._format_charge_device_label(imei)}
            for imei in devices
        ]
        if self._charge_modified:
            save_label = (
                "保存以上所有设备修改并完成"
                if self._is_zh_language()
                else "Save all changes and finish"
            )
            options.append({"value": CHARGE_DONE_SENTINEL, "label": save_label})

        default_choice = (
            CHARGE_DONE_SENTINEL
            if self._charge_modified
            else (self._selected_imei if self._selected_imei in devices else devices[0])
        )

        return self.async_show_form(
            step_id="charge_select",
            data_schema=vol.Schema(
                {
                    vol.Required(CHARGE_TARGET_IMEI, default=default_choice): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            multiple=False,
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=self._errors,
        )

    async def async_step_charge_config(self, user_input=None):
        """Configure per-IMEI charging interval and full-charge voltage threshold."""
        self._errors = {}
        devices = self._get_charge_devices()
        imei = self._selected_imei or (devices[0] if devices else "")
        if not imei:
            return await self.async_step_user()

        multi_device = len(devices) > 1

        if user_input is not None:
            raw_days = user_input.get(CHARGE_FIELD_INTERVAL, 0)
            raw_volts = user_input.get(CHARGE_FIELD_FULL_VOLTAGE, 0.0)
            continue_other = bool(user_input.get(CHARGE_FIELD_CONTINUE, False)) if multi_device else False

            try:
                days = int(raw_days)
            except (TypeError, ValueError):
                days = 0

            try:
                full_v = round(float(raw_volts or 0.0), 2)
            except (TypeError, ValueError):
                full_v = 0.0

            if days < 0 or days > 365:
                self._errors[CHARGE_FIELD_INTERVAL] = "invalid_charge_interval"
            elif full_v < 0.0 or full_v > 160.0:
                self._errors[CHARGE_FIELD_FULL_VOLTAGE] = "invalid_charge_full_voltage"
            else:
                self._options.pop(CONF_PASSWORD, None)
                self._options.pop(imei, None)
                if 0 < days <= 365:
                    self._options[CHARGE_INTERVAL_PREFIX + imei] = days
                    # 始终写入单设备键值（即使为 0.0），用于明确覆盖旧版全局电压阈值
                    self._options[CHARGE_FULL_VOLTAGE_PREFIX + imei] = full_v
                else:
                    self._options.pop(CHARGE_INTERVAL_PREFIX + imei, None)
                    self._options.pop(CHARGE_FULL_VOLTAGE_PREFIX + imei, None)

                # 清理已不在账号设备列表中的陈旧充电配置键
                for key in list(self._options):
                    key_str = str(key)
                    if key_str.startswith(CHARGE_INTERVAL_PREFIX) and key_str[len(CHARGE_INTERVAL_PREFIX):] not in devices:
                        self._options.pop(key, None)
                    elif key_str.startswith(CHARGE_FULL_VOLTAGE_PREFIX) and key_str[len(CHARGE_FULL_VOLTAGE_PREFIX):] not in devices:
                        self._options.pop(key, None)

                self._charge_modified = True
                if continue_other:
                    return await self.async_step_charge_select()
                return self.async_create_entry(title="", data=self._options)

        current_days = self._get_device_charge_interval(imei)
        current_volts = self._get_device_charge_full_voltage(imei)

        schema_dict = {
            vol.Optional(CHARGE_FIELD_INTERVAL, default=current_days): NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=365,
                    step=1,
                    unit_of_measurement="天" if self._is_zh_language() else "days",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(CHARGE_FIELD_FULL_VOLTAGE, default=current_volts): NumberSelector(
                NumberSelectorConfig(
                    min=0.0,
                    max=160.0,
                    step=0.1,
                    unit_of_measurement="V",
                    mode=NumberSelectorMode.BOX,
                )
            ),
        }
        if multi_device:
            schema_dict[vol.Optional(CHARGE_FIELD_CONTINUE, default=False)] = bool

        return self.async_show_form(
            step_id="charge_config",
            data_schema=vol.Schema(schema_dict),
            description_placeholders={"imei": imei},
            errors=self._errors,
        )

    def update_password_from_user_input(self, entry_password: str | None, user_input: dict[str, any]) -> dict[str, any]:
        """Avoid reflecting stored password in UI via sentinel replacement."""
        substituted_used_data = dict(user_input)
        user_password: str | None = substituted_used_data.pop(CONF_PASSWORD, None)
        password_changed = user_password is not None and user_password != PWD_NOT_CHANGED
        password = user_password if password_changed else entry_password
        substituted_used_data[CONF_PASSWORD] = password
        return substituted_used_data

    async def async_step_user(self, user_input=None):
        """Handle general integration options."""
        self._errors = {}
        webhost = self.config_entry.data.get(CONF_WEB_HOST)

        if user_input is not None:
            cutoff_v = float(user_input.get(CONF_LOW_VOLT_CUTOFF, 0.0) or 0.0)
            recover_v = float(user_input.get(CONF_LOW_VOLT_RECOVER, 0.0) or 0.0)

            if webhost == "gps_mqtt" and cutoff_v > 0 and recover_v > 0 and recover_v <= cutoff_v:
                self._errors["base"] = "invalid_low_volt_recover"
            else:
                updated_user_input = self.update_password_from_user_input(
                    self.config_entry.data.get(CONF_PASSWORD), user_input
                )
                new_password = updated_user_input.pop(CONF_PASSWORD)
                password_changed = new_password != self.config_entry.data.get(CONF_PASSWORD)

                if password_changed:
                    new_data = dict(self.config_entry.data)
                    new_data[CONF_PASSWORD] = new_password
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        data=new_data,
                    )

                # 保留已配置的单设备充电参数（charge_interval_* 与 charge_full_voltage_*）
                updated_options = dict(self._options)
                updated_options.pop(CONF_PASSWORD, None)
                updated_options.update(updated_user_input)

                if webhost in CHARGE_STATS_PLATFORMS:
                    valid_devices = set(self._get_charge_devices())
                    for key in list(updated_options):
                        key_str = str(key)
                        if key_str.startswith(CHARGE_INTERVAL_PREFIX) and key_str[len(CHARGE_INTERVAL_PREFIX):] not in valid_devices:
                            updated_options.pop(key, None)
                        elif key_str.startswith(CHARGE_FULL_VOLTAGE_PREFIX) and key_str[len(CHARGE_FULL_VOLTAGE_PREFIX):] not in valid_devices:
                            updated_options.pop(key, None)

                options_changed = updated_options != dict(self.config_entry.options)
                if password_changed and not options_changed:
                    await self.hass.config_entries.async_reload(self.config_entry.entry_id)

                return self.async_create_entry(title="", data=updated_options)

        listoptions = []
        for deviceconfig in self.config_entry.data.get(CONF_DEVICES, []):
            listoptions.append({"value": deviceconfig, "label": deviceconfig})

        if webhost == "tuqiang123.com":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_TOTALKM, "label": "totalkm"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
                {"value": KEY_BATTERY, "label": "powbattery"},
                {"value": KEY_TODAY_DIS, "label": "today_dis"},
                {"value": KEY_YESTERDAY_DIS, "label": "yesterday_dis"},
                {"value": KEY_MONTH_DIS, "label": "month_dis"},
                {"value": KEY_YEAR_DIS, "label": "year_dis"},
                {"value": KEY_CHARGE_DURATION, "label": "charge_duration"},
                {"value": KEY_CHARGE_DISTANCE, "label": "charge_distance"},
            ]
            SWITCHSLIST = [
                {"value": "defence", "label": "defence"},
                {"value": "defencemode", "label": "defencemode"},
                {"value": "open_lock", "label": "open_lock"},
            ]
            BUTTONSLIST = [
                {"value": "nowtrack", "label": "nowtrack"},
            ]
        elif webhost == "hellobike.com":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
                {"value": KEY_BATTERY, "label": "powbattery"},
            ]
            SWITCHSLIST = [
                {"value": "defence", "label": "defence"},
                {"value": "open_lock", "label": "open_lock"},
            ]
            BUTTONSLIST = [
                {"value": "bell", "label": "bell"},
            ]
        elif webhost == "gooddriver.cn":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_TOTALKM, "label": "totalkm"},
                {"value": KEY_ACC, "label": "acc"},
            ]
            SWITCHSLIST = []
            BUTTONSLIST = []
        elif webhost == "cmobd.com":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
            ]
            SWITCHSLIST = []
            BUTTONSLIST = []
        elif webhost == "auto.amap.com":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_LASTRUNTIME, "label": "lastruntime"},
                {"value": KEY_LASTONLINETIME, "label": "lastonlinetime"},
                {"value": KEY_LASTOFFLINETIME, "label": "lastofflinetime"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_STATUS, "label": "status"},
            ]
            SWITCHSLIST = []
            BUTTONSLIST = []
        elif webhost == "macless_haystack":
            SENSORSLIST = [
                {"value": KEY_LASTSEEN, "label": "lastseen"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_BATTERY_STATUS, "label": "battery_status"},
            ]
            SWITCHSLIST = []
            BUTTONSLIST = []
        elif webhost == "gps_mqtt":
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_LASTRUNTIME, "label": "lastruntime"},
                {"value": KEY_LASTONLINETIME, "label": "lastonlinetime"},
                {"value": KEY_LASTOFFLINETIME, "label": "lastofflinetime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_TOTALKM, "label": "totalkm"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
                {"value": KEY_RUNORSTOP, "label": "runorstop"},
                {"value": KEY_SHAKE, "label": "shake"},
                {"value": KEY_BATTERY, "label": "powbattery"},
                {"value": KEY_SLEEP_MODE, "label": "sleep_mode"},
                {"value": KEY_LOW_VOLTAGE, "label": "low_voltage"},
                {"value": KEY_OFFLINE_REASON, "label": "offline_reason"},
                {"value": KEY_CHARGE_DURATION, "label": "charge_duration"},
                {"value": KEY_CHARGE_DISTANCE, "label": "charge_distance"},
            ]
            SWITCHSLIST = [
                {"value": "open_lock", "label": "open_lock"},
                {"value": "open_lock2", "label": "open_lock2"},
            ]
            BUTTONSLIST = [
                {"value": "nowtrack", "label": "nowtrack"},
                {"value": "reboot", "label": "reboot"},
            ]
        elif webhost == "niu.com":
            SENSORSLIST = [
                {"value": KEY_BATTERY, "label": "powbattery"},
                {"value": KEY_BATTERY_STATUS, "label": "battery_status"},
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSEEN, "label": "lastseen"},
                {"value": KEY_TOTALKM, "label": "totalkm"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
                {"value": KEY_RUNORSTOP, "label": "runorstop"},
                {"value": KEY_ADDRESS, "label": "address"},
            ]
            SWITCHSLIST = [
                {"value": "open_lock", "label": "open_lock (ACC Power)"},
            ]
            BUTTONSLIST = [
                {"value": "openseat", "label": "openseat"},
            ]
        else:
            SENSORSLIST = [
                {"value": KEY_PARKING_TIME, "label": "parkingtime"},
                {"value": KEY_LASTSTOPTIME, "label": "laststoptime"},
                {"value": KEY_ADDRESS, "label": "address"},
                {"value": KEY_SPEED, "label": "speed"},
                {"value": KEY_TOTALKM, "label": "totalkm"},
                {"value": KEY_STATUS, "label": "status"},
                {"value": KEY_ACC, "label": "acc"},
                {"value": KEY_BATTERY, "label": "powbattery"},
            ]
            SWITCHSLIST = []
            BUTTONSLIST = []

        option_schema = {}
        if webhost == "tuqiang123.com":
            option_schema[
                vol.Optional(
                    CONF_POSITION_DISTANCE,
                    default=self.config_entry.options.get(CONF_POSITION_DISTANCE, 0),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=0, max=10000))

        schema_dict = {
            vol.Required(CONF_PASSWORD, default=PWD_NOT_CHANGED): TextSelector(TextSelectorConfig(multiline=True)),
            vol.Optional(
                CONF_DEVICE_IMEI,
                default=self.config_entry.options.get(CONF_DEVICE_IMEI, []),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=listoptions,
                    multiple=True,
                    translation_key=CONF_DEVICE_IMEI,
                )
            ),
            vol.Optional(
                CONF_UPDATE_INTERVAL,
                default=self.config_entry.options.get(CONF_UPDATE_INTERVAL, 60),
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
            vol.Optional(
                CONF_GPS_CONVER,
                default=self.config_entry.options.get(CONF_GPS_CONVER, "wgs84"),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        {"value": "wgs84", "label": "wgs84"},
                        {"value": "gcj02", "label": "gcj02"},
                        {"value": "bd09", "label": "bd09"},
                    ],
                    multiple=False,
                    translation_key=CONF_GPS_CONVER,
                )
            ),
            vol.Optional(
                CONF_ATTR_SHOW,
                default=self.config_entry.options.get(CONF_ATTR_SHOW, True),
            ): bool,
            vol.Optional(
                CONF_WITH_MAP_CARD,
                default=self.config_entry.options.get(CONF_WITH_MAP_CARD, "none"),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        {"value": "none", "label": "none"},
                        {"value": "baidu-map", "label": "baidu-map"},
                        {"value": "gaode-map", "label": "gaode-map"},
                    ],
                    multiple=False,
                    translation_key=CONF_WITH_MAP_CARD,
                )
            ),
            vol.Optional(
                CONF_SENSORS,
                default=self.config_entry.options.get(CONF_SENSORS, []),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SENSORSLIST,
                    multiple=True,
                    translation_key=CONF_SENSORS,
                )
            ),
            vol.Optional(
                CONF_SWITCHS,
                default=self.config_entry.options.get(CONF_SWITCHS, []),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SWITCHSLIST,
                    multiple=True,
                    translation_key=CONF_SWITCHS,
                )
            ),
            vol.Optional(
                CONF_BUTTONS,
                default=self.config_entry.options.get(CONF_BUTTONS, []),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=BUTTONSLIST,
                    multiple=True,
                    translation_key=CONF_BUTTONS,
                )
            ),
            **option_schema,
            vol.Optional(
                CONF_UPDATE_ADDRESSDISTANCE,
                default=self.config_entry.options.get(CONF_UPDATE_ADDRESSDISTANCE, 50),
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=10000)),
            vol.Optional(
                CONF_ADDRESSAPI,
                default=self.config_entry.options.get(CONF_ADDRESSAPI, "none"),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        {"value": "none", "label": "none"},
                        {"value": "gaode", "label": "gaode"},
                        {"value": "baidu", "label": "baidu"},
                        {"value": "tencent", "label": "tencent"},
                    ],
                    multiple=False,
                    translation_key=CONF_ADDRESSAPI,
                )
            ),
            vol.Optional(
                CONF_ADDRESSAPI_KEY,
                default=self.config_entry.options.get(CONF_ADDRESSAPI_KEY, ""),
            ): str,
            vol.Optional(
                CONF_PRIVATE_KEY,
                default=self.config_entry.options.get(CONF_PRIVATE_KEY, ""),
            ): str,
        }

        if webhost == "gps_mqtt":
            schema_dict[
                vol.Optional(
                    CONF_LOW_VOLT_CUTOFF,
                    default=float(self.config_entry.options.get(CONF_LOW_VOLT_CUTOFF, 0.0)),
                )
            ] = NumberSelector(
                NumberSelectorConfig(
                    min=0.0,
                    max=150.0,
                    step=0.1,
                    unit_of_measurement="V",
                    mode=NumberSelectorMode.BOX,
                )
            )
            schema_dict[
                vol.Optional(
                    CONF_LOW_VOLT_RECOVER,
                    default=float(self.config_entry.options.get(CONF_LOW_VOLT_RECOVER, 0.0)),
                )
            ] = NumberSelector(
                NumberSelectorConfig(
                    min=0.0,
                    max=160.0,
                    step=0.1,
                    unit_of_measurement="V",
                    mode=NumberSelectorMode.BOX,
                )
            )
            schema_dict[
                vol.Optional(
                    CONF_LOW_VOLT_FLYMODE,
                    default=bool(self.config_entry.options.get(CONF_LOW_VOLT_FLYMODE, False)),
                )
            ] = bool

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(schema_dict),
            errors=self._errors,
        )
