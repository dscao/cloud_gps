import logging
import json
import time
import datetime
import math
import asyncio
from datetime import timedelta
import paho.mqtt.client as mqtt
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import slugify
import homeassistant.util.dt as dt_util

_LOGGER = logging.getLogger(__name__)

EARTH_RADIUS = 6378.137          # 地球半径（公里）
MIN_DISTANCE_FOR_MOVEMENT = 50   # 常规移动最小距离阈值（米）
MIN_SPEED_FOR_MOVEMENT = 1.0     # 判定移动最小速度阈值（km/h）
MAX_PLAUSIBLE_SPEED_KMH = 300.0  # 过滤 GPS 飞点的最大合理速度（km/h）
PERSIST_DELAY_SECONDS = 60       # 持久化防抖间隔（秒）

OFFLINE_CHECK_INTERVAL = 60      # 心跳超时巡检周期（秒）
OFFLINE_TIMEOUT_ACTIVE = 300     # 活跃状态（ACC 开 / 震动 / 行驶）超时阈值（秒）
OFFLINE_TIMEOUT_IDLE = 4200      # 静止停车状态超时阈值（秒，匹配 Lua 3600s 心跳）
CFG_SYNC_COOLDOWN_SEC = 60       # 欠压阈值自动重发冷却间隔（秒）


def normalize_lv_config(cutoff_v: float, recover_v: float = 0.0, flymode: bool = False) -> dict:
    """将 HA 中的伏特（V）配置标准化为 780EG 所需的毫伏（mV）字典"""
    cutoff_val = max(0.0, float(cutoff_v or 0.0))
    recover_val = max(0.0, float(recover_v or 0.0))
    fly_flag = 1 if flymode else 0

    if cutoff_val <= 0.0:
        return {"lv_cut": 0, "lv_rec": 0, "lv_fly": fly_flag}

    cutoff_mv = int(round(cutoff_val * 1000))
    if recover_val <= cutoff_val:
        recover_mv = cutoff_mv + max(500, int(round(cutoff_mv * 0.05)))
    else:
        recover_mv = int(round(recover_val * 1000))

    return {"lv_cut": cutoff_mv, "lv_rec": recover_mv, "lv_fly": fly_flag}


class DateTimeEncoder(json.JSONEncoder):
    """用于将 datetime 对象序列化为 ISO 格式字符串的 JSON 编码器。"""

    def default(self, obj):
        if isinstance(obj, datetime.datetime):
            return obj.isoformat()
        return super().default(obj)


class SimpleMQTTManager:
    """简洁稳定的 MQTT 连接管理器"""

    def __init__(self, hass_loop, connection_str, topic=None):
        self.hass_loop = hass_loop
        self.connection_str = connection_str
        self.base_topic = topic
        self.mqtt_client = None
        self.mqtt_clientid = None
        self._is_connected = False
        self._should_run = True
        self._reconnect_task = None
        self._message_callback = None

        self._connected_event = asyncio.Event()
        self._connect_lock = asyncio.Lock()

        self._parse_mqtt_info()

    def _parse_connection(self, server_str):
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

    def _parse_mqtt_info(self):
        mqtt_parts = self.connection_str.split("||")
        if len(mqtt_parts) < 3:
            raise ValueError(
                "Invalid MQTT connection format. Expected: 'server||username||password||clientID'"
            )

        server_str = mqtt_parts[0]
        self.mqtt_server, self.mqtt_port, self.use_ssl = self._parse_connection(server_str)
        self.mqtt_username = mqtt_parts[1]
        self.mqtt_password = mqtt_parts[2]
        if len(mqtt_parts) >= 4 and mqtt_parts[3]:
            self.mqtt_clientid = mqtt_parts[3]

    def get_command_topic(self):
        """获取命令主题，格式为 <base_topic>/command"""
        if not self.base_topic:
            return "command"
        if self.base_topic.endswith("/#"):
            base = self.base_topic[:-2].rstrip("/")
            return f"{base}/command" if base else "command"
        if "/" in self.base_topic:
            return f"{self.base_topic.rstrip('/')}/command"
        return f"{self.base_topic}command"

    def set_message_callback(self, callback):
        self._message_callback = callback
        if self.mqtt_client:
            self.mqtt_client.on_message = self._on_message_wrapper

    def _create_mqtt_client(self, client_id):
        """兼容 paho-mqtt 1.x 与 2.x"""
        try:
            return mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION1,
                client_id=client_id,
            )
        except AttributeError:
            return mqtt.Client(client_id=client_id)

    async def connect(self):
        """连接 MQTT 服务器（加锁防并发重复建连）"""
        async with self._connect_lock:
            if self._is_connected and self._connected_event.is_set():
                _LOGGER.debug("MQTT client already connected and ready.")
                return True

            if self.mqtt_client:
                _LOGGER.debug("Closing existing MQTT client before new connection attempt.")
                await self.safe_disconnect()

            client_id_prefix = slugify(self.mqtt_username) if self.mqtt_username else "ha_mqtt"
            client_id = self.mqtt_clientid or f"{client_id_prefix}_{int(time.time())}"
            self.mqtt_client = self._create_mqtt_client(client_id)

            if self.mqtt_username not in (None, "", "None"):
                self.mqtt_client.username_pw_set(self.mqtt_username, self.mqtt_password)
            if self.use_ssl:
                self.mqtt_client.tls_set()
                self.mqtt_client.tls_insecure_set(True)

            self.mqtt_client.on_connect = self._on_connect
            self.mqtt_client.on_disconnect = self._on_disconnect
            self.mqtt_client.on_message = self._on_message_wrapper

            self._connected_event.clear()
            self._is_connected = False

            _LOGGER.info("Connecting to MQTT broker at %s:%s", self.mqtt_server, self.mqtt_port)
            try:
                await self.hass_loop.run_in_executor(
                    None, self.mqtt_client.connect, self.mqtt_server, self.mqtt_port, 60
                )
                await self.hass_loop.run_in_executor(None, self.mqtt_client.loop_start)
                await asyncio.wait_for(self._connected_event.wait(), timeout=10)
                _LOGGER.info("MQTT client connected and ready.")
                return True
            except asyncio.TimeoutError:
                _LOGGER.error("MQTT connection timed out waiting for CONNACK/SUBACK.")
            except Exception as e:
                _LOGGER.error("Failed to connect to MQTT broker: %s", e, exc_info=True)

            self._is_connected = False
            self._connected_event.clear()
            if self._should_run:
                self._trigger_reconnect_from_loop()
            return False

    def _trigger_reconnect_from_loop(self):
        if not self._should_run:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return
        self._reconnect_task = self.hass_loop.create_task(self._reconnect_loop())

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            _LOGGER.info("Connected to MQTT broker (rc=0).")
            topic = self.base_topic
            if topic:
                result, mid = client.subscribe(topic)
                if result == mqtt.MQTT_ERR_SUCCESS:
                    _LOGGER.info("Subscribed to topic: %s (mid=%s)", topic, mid)
                    self.hass_loop.call_soon_threadsafe(self._mark_connected, True)
                    return
                _LOGGER.error("Failed to subscribe to %s: %s", topic, mqtt.error_string(result))
            else:
                self.hass_loop.call_soon_threadsafe(self._mark_connected, True)
                return
        else:
            _LOGGER.error("MQTT connect failed (rc=%s): %s", rc, mqtt.connack_string(rc))

        self.hass_loop.call_soon_threadsafe(self._mark_connected, False)
        if self._should_run:
            self.hass_loop.call_soon_threadsafe(self._trigger_reconnect_from_loop)

    def _mark_connected(self, connected: bool):
        self._is_connected = connected
        if connected:
            self._connected_event.set()
        else:
            self._connected_event.clear()

    def _on_disconnect(self, client, userdata, rc):
        if rc != 0:
            _LOGGER.warning("MQTT unexpected disconnect (rc=%s): %s", rc, mqtt.error_string(rc))
        else:
            _LOGGER.info("MQTT disconnected cleanly.")

        self.hass_loop.call_soon_threadsafe(self._mark_connected, False)
        if self._should_run and rc != 0:
            self.hass_loop.call_soon_threadsafe(self._trigger_reconnect_from_loop)

    def _on_message_wrapper(self, client, userdata, msg):
        if self._message_callback:
            self.hass_loop.call_soon_threadsafe(
                self.hass_loop.create_task,
                self._message_callback(msg.topic, msg.payload),
            )
        else:
            _LOGGER.warning("MQTT message received but no callback is set.")

    async def _reconnect_loop(self):
        """重连循环（指数退避）"""
        attempts = 0
        base_delay = 5
        max_delay = 300

        while self._should_run and not self._is_connected:
            delay = 3 if "bemfa.com" in self.mqtt_server else min(base_delay * (2 ** attempts), max_delay)
            _LOGGER.info("Attempting MQTT reconnect in %ss (attempt %s)", delay, attempts + 1)
            await asyncio.sleep(delay)

            if not self._should_run or self._is_connected:
                return
            try:
                if await self.connect():
                    _LOGGER.info("Reconnected successfully.")
                    return
            except Exception as e:
                _LOGGER.error("Reconnect attempt failed: %s", e)
            attempts += 1

    async def publish(self, message, topic=None, qos=1):
        """发布 MQTT 消息"""
        publish_topic = topic or self.base_topic

        if not self.is_connected():
            _LOGGER.warning("MQTT not connected for publish to %s, attempting connect...", publish_topic)
            if not await self.connect():
                _LOGGER.error("Failed to establish MQTT connection for publish to %s.", publish_topic)
                return False

        try:
            payload = message if isinstance(message, str) else json.dumps(message)
            info = await self.hass_loop.run_in_executor(
                None, self.mqtt_client.publish, publish_topic, payload, qos
            )
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"publish rc={info.rc}: {mqtt.error_string(info.rc)}")
            _LOGGER.debug("Published to %s: %s", publish_topic, payload)
            return True
        except Exception as e:
            _LOGGER.error("Error publishing message to %s: %s", publish_topic, e, exc_info=True)
            self._mark_connected(False)
            self._trigger_reconnect_from_loop()
            return False

    def is_connected(self):
        return self._is_connected and self._connected_event.is_set()

    async def stop(self):
        _LOGGER.info("Stopping MQTT Manager...")
        self._should_run = False

        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass

        self._mark_connected(False)
        await self.safe_disconnect()

    async def monitor_connection(self):
        """监控连接状态并自动重连"""
        while self._should_run:
            if not self.is_connected():
                _LOGGER.warning("MQTT connection lost, scheduling reconnect...")
                self._trigger_reconnect_from_loop()
            await asyncio.sleep(30)

    async def safe_disconnect(self):
        if not self.mqtt_client:
            return
        try:
            await asyncio.wait_for(
                self.hass_loop.run_in_executor(None, self._sync_disconnect),
                timeout=5.0,
            )
            _LOGGER.info("MQTT client stopped successfully.")
        except asyncio.TimeoutError:
            _LOGGER.warning("Forcing MQTT client cleanup after disconnect timeout.")
        except Exception as e:
            _LOGGER.error("Disconnection error: %r", e)
        finally:
            self._force_cleanup()

    def _sync_disconnect(self):
        client = self.mqtt_client
        if not client:
            return
        try:
            client.disconnect()
            client.loop_stop()
        except Exception as e:
            _LOGGER.debug("Sync disconnect error: %s", e)

    def _force_cleanup(self):
        if self.mqtt_client:
            try:
                sock = self.mqtt_client.socket()
                if sock:
                    sock.close()
            except Exception:
                pass
            finally:
                self.mqtt_client = None
        self._mark_connected(False)


class DataFetcher:
    """处理 MQTT 数据、维护设备状态、超时离线检测及动态欠压阈值同步"""

    def __init__(
        self,
        hass,
        mqtt_manager,
        device_imei,
        location_key,
        lv_config=None,
        active_timeout: int = OFFLINE_TIMEOUT_ACTIVE,
        idle_timeout: int = OFFLINE_TIMEOUT_IDLE,
        check_interval: int = OFFLINE_CHECK_INTERVAL,
    ):
        self.hass = hass
        self.location_key = location_key
        self.device_imei = [device_imei] if isinstance(device_imei, str) else list(device_imei)

        self.mqtt_manager = mqtt_manager
        self.mqtt_manager.set_message_callback(self._handle_mqtt_message)

        if lv_config is not None:
            self._target_lv_cfg = normalize_lv_config(
                lv_config.get("cutoff_v", 0.0),
                lv_config.get("recover_v", 0.0),
                lv_config.get("flymode", False),
            )
        else:
            self._target_lv_cfg = None

        self._last_cfg_sync_ts = {}
        self._active_timeout = active_timeout
        self._idle_timeout = idle_timeout
        self._check_interval = check_interval
        self._unsub_offline_check = None

        self.state_history = {}
        self.deviceinfo = {}
        self.trackerdata = {}
        self.server_distance = 0
        self._stopped = False

        self._coordinator_update_callback = None
        self._last_received_data = {}

        self._store = Store(
            hass,
            version=1,
            key=f"mqtt_gps_{slugify(location_key)}",
            private=False,
            encoder=DateTimeEncoder,
        )
        self._persisted_data_loaded = False
        self._load_lock = asyncio.Lock()

        self.hass.async_create_task(self._load_persisted_data())
        self._start_offline_watchdog()

    def _start_offline_watchdog(self):
        if self._unsub_offline_check is not None:
            return
        self._unsub_offline_check = async_track_time_interval(
            self.hass,
            self._async_check_offline_timeouts,
            timedelta(seconds=self._check_interval),
        )
        _LOGGER.debug(
            "Started offline watchdog (interval=%ss, active=%ss, idle=%ss).",
            self._check_interval,
            self._active_timeout,
            self._idle_timeout,
        )

    async def async_stop(self):
        """卸载集成或 HA 关闭时停止巡检并立即落盘"""
        self._stopped = True
        if self._unsub_offline_check is not None:
            self._unsub_offline_check()
            self._unsub_offline_check = None
        await self._persist_data()
        _LOGGER.debug("DataFetcher stopped and state persisted.")

    async def async_sync_lv_config(self, imei: str | None = None, force: bool = False) -> bool:
        """向 780EG 下发欠压保护配置指令 set_cfg"""
        if self._stopped or self._target_lv_cfg is None:
            return False
        if not self.mqtt_manager.is_connected():
            _LOGGER.debug("MQTT not connected, skip set_cfg sync.")
            return False

        key = imei or "__all__"
        now_ts = time.monotonic()
        last_ts = self._last_cfg_sync_ts.get(key, 0.0)
        if not force and (now_ts - last_ts) < CFG_SYNC_COOLDOWN_SEC:
            return False

        self._last_cfg_sync_ts[key] = now_ts
        cmd_payload = {
            "cmd": "set_cfg",
            "lv_cut": self._target_lv_cfg["lv_cut"],
            "lv_rec": self._target_lv_cfg["lv_rec"],
            "lv_fly": self._target_lv_cfg["lv_fly"],
        }
        command_topic = self.mqtt_manager.get_command_topic()
        _LOGGER.info("Syncing LV config to %s via %s: %s", key, command_topic, cmd_payload)
        return await self.mqtt_manager.publish(cmd_payload, topic=command_topic)

    def _is_lv_cfg_matched(self, state: dict) -> bool:
        if self._target_lv_cfg is None:
            return True
        dev_cut = state.get("lv_cut")
        dev_rec = state.get("lv_rec")
        dev_fly = state.get("lv_fly")
        if dev_cut is None or dev_rec is None or dev_fly is None:
            return False
        try:
            return (
                int(dev_cut) == self._target_lv_cfg["lv_cut"]
                and int(dev_rec) == self._target_lv_cfg["lv_rec"]
                and int(dev_fly) == self._target_lv_cfg["lv_fly"]
            )
        except (ValueError, TypeError):
            return False

    def _get_lv_sync_status(self, state: dict) -> str:
        if self._target_lv_cfg is None:
            return "未配置"
        if self._is_lv_cfg_matched(state):
            return "已关闭(已同步)" if self._target_lv_cfg["lv_cut"] == 0 else "已同步"
        if state.get("lv_cut") is None:
            return "待同步"
        return "不一致(待同步)"

    def _get_timeout_for_state(self, state: dict) -> int:
        is_active = (
            state.get("acc", 1) == 0
            or state.get("s", 0) == 1
            or state.get("runorstop") == "运动"
        )
        return self._active_timeout if is_active else self._idle_timeout

    async def _async_check_offline_timeouts(self, _now=None):
        """服务端心跳超时兜底检测（兼容无标准 LWT 的平台如巴法云）"""
        if self._stopped or not self._persisted_data_loaded:
            return
        if not self.mqtt_manager.is_connected():
            _LOGGER.debug("MQTT broker not connected, skipping device heartbeat timeout check.")
            return

        now_utc = dt_util.utcnow()
        any_changed = False

        for imei in self.device_imei:
            state = self.state_history.get(imei)
            if not state or state.get("ol", 1) == 0:
                continue

            last_update = state.get("lastupdate")
            if not isinstance(last_update, datetime.datetime):
                continue
            if last_update.tzinfo is None:
                last_update = last_update.replace(tzinfo=datetime.timezone.utc)

            elapsed = (now_utc - last_update).total_seconds()
            timeout_limit = self._get_timeout_for_state(state)

            if elapsed >= timeout_limit:
                reason = "欠压休眠" if state.get("slp") == 2 else "心跳超时"
                _LOGGER.warning(
                    "Device %s timed out (%.0fs since last update, limit=%ss). Marking offline (%s).",
                    imei,
                    elapsed,
                    timeout_limit,
                    reason,
                )
                state["ol"] = 0
                state["old_ol"] = 0
                state["offline_reason"] = reason
                state["lastofflinetime"] = now_utc
                state["speed"] = 0.0
                if state.get("runorstop") == "运动":
                    state["runorstop"] = "停止"
                    state["laststoptime"] = dt_util.as_timestamp(now_utc)

                any_changed = True
                new_device_data = self._build_device_data(imei, state)
                if self._coordinator_update_callback:
                    await self._coordinator_update_callback(imei, new_device_data)

        if any_changed:
            self._schedule_persist_data()

    def set_coordinator_update_callback(self, callback):
        self._coordinator_update_callback = callback
        _LOGGER.debug("DataFetcher registered coordinator update callback.")

    def _create_default_state(self):
        now = dt_util.utcnow()
        return {
            "gps": {"lat": 0.0, "lng": 0.0, "speed": 0.0, "course": 0.0, "accuracy": 0},
            "lbs": {"lat": 0.0, "lng": 0.0},
            "s": 0,
            "acc": 1,
            "adc": 0,
            "csq": 0,
            "f": 0,
            "ol": 1,
            "slp": 0,
            "lv": 0,
            "lv_cut": None,
            "lv_rec": None,
            "lv_fly": None,
            "offline_reason": "正常",
            "m": 0,
            "In1": 0,
            "In2": 0,
            "t": now,
            "lastupdate": now,
            "last_gps_ts": None,
            "laststoptime": dt_util.as_timestamp(now),
            "lastruntime": None,
            "runorstop": "停止",
            "speed": 0.0,
            "course": 0.0,
            "server_distance": 0.0,
            "totalkm": 0.0,
            "latitude": 0.0,
            "longitude": 0.0,
            "old_ol": 1,
        }

    async def _handle_mqtt_message(self, topic, payload_bytes):
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
            if not isinstance(payload, dict):
                _LOGGER.warning("Ignoring non-dict MQTT payload on %s: %s", topic, payload)
                return

            _LOGGER.debug("Processing MQTT message on topic %s: %s", topic, payload)

            payload_imei = payload.get("imei")
            if payload_imei and payload_imei in self.device_imei:
                target_imeis = [payload_imei]
            else:
                target_imeis = self.device_imei

            for imei in target_imeis:
                await self._process_single_device_data(imei, payload)

        except json.JSONDecodeError:
            _LOGGER.error("MQTT payload is not valid JSON: %s", payload_bytes.decode("utf-8", errors="replace"))
        except Exception as e:
            _LOGGER.error("Error handling MQTT message: %s", e, exc_info=True)

    def _parse_device_time(self, value):
        if isinstance(value, (int, float)):
            return dt_util.utc_from_timestamp(value)
        if isinstance(value, str):
            parsed = dt_util.parse_datetime(value)
            if parsed:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
                return dt_util.as_utc(parsed)
            _LOGGER.warning("Failed to parse datetime string '%s', using utcnow.", value)
            return dt_util.utcnow()
        return dt_util.utcnow()

    async def _process_single_device_data(self, imei: str, payload: dict):
        if not self._persisted_data_loaded:
            await self._load_persisted_data()

        if imei not in self.state_history:
            self.state_history[imei] = self._create_default_state()

        state = self.state_history[imei]
        now_utc = dt_util.utcnow()
        now_ts = dt_util.as_timestamp(now_utc)
        prev_runorstop = state.get("runorstop", "停止")

        has_gps = isinstance(payload.get("gps"), dict)
        is_manual_locate = bool(payload.get("dw"))
        is_turn_point = bool(payload.get("tp"))
        is_lwt_offline = (payload.get("ol") == 0)
        is_cmd_ack = ("cmd" in payload and "res" in payload)

        # 1. 合并本包字段
        for key, value in payload.items():
            if key == "gps" and isinstance(value, dict):
                state.setdefault("gps", {})
                for gps_key, gps_value in value.items():
                    if gps_value is not None:
                        state["gps"][gps_key] = gps_value
            elif key == "lbs" and isinstance(value, dict):
                state.setdefault("lbs", {})
                for lbs_key, lbs_value in value.items():
                    if lbs_value is not None:
                        state["lbs"][lbs_key] = lbs_value
            elif key == "t":
                state["t"] = self._parse_device_time(value)
            elif key not in ("dw", "tp", "cmd", "res") and value is not None:
                state[key] = value

        # 2. 区分欠压休眠、LWT 离线与常规业务包
        if is_lwt_offline:
            state["ol"] = 0
            state["offline_reason"] = "欠压休眠" if state.get("slp") == 2 else "遗嘱离线"
            state["speed"] = 0.0
            state["runorstop"] = "停止"
        else:
            state["ol"] = 1
            state["offline_reason"] = "正常"
            state["lastupdate"] = now_utc

            # 检查欠压配置一致性，不一致或上线同步时自动补发 set_cfg
            if self._target_lv_cfg is not None:
                reported_cfg = any(k in payload for k in ("lv_cut", "lv_rec", "lv_fly"))
                if (reported_cfg and not self._is_lv_cfg_matched(state)) or (
                    payload.get("ol") == 1 and not is_cmd_ack and not self._is_lv_cfg_matched(state)
                ):
                    self.hass.async_create_task(self.async_sync_lv_config(imei=imei, force=False))

        # 3. 坐标、里程与运动状态计算
        shake_val = state.get("s", 0)
        acc_val = state.get("acc", 1)
        is_active = (shake_val == 1) or (acc_val == 0)

        if not is_lwt_offline:
            if has_gps:
                latitude = float(state["gps"].get("lat", 0.0))
                longitude = float(state["gps"].get("lng", 0.0))
                speed = float(state["gps"].get("speed", 0.0))
                course = float(state["gps"].get("course", 0.0))
                gps_valid = (latitude != 0.0 or longitude != 0.0)

                last_lat = float(state.get("latitude", 0.0))
                last_lng = float(state.get("longitude", 0.0))
                has_last_pos = (last_lat != 0.0 or last_lng != 0.0)

                if gps_valid:
                    state["course"] = course
                    if not has_last_pos:
                        state["latitude"] = latitude
                        state["longitude"] = longitude
                        state["server_distance"] = 0.0
                        state["last_gps_ts"] = now_ts
                        state["speed"] = speed if is_active else 0.0
                        state["runorstop"] = "运动" if (is_active and speed >= MIN_SPEED_FOR_MOVEMENT) else "停止"
                    else:
                        dist_m = self.get_distance(latitude, longitude, last_lat, last_lng)
                        state["server_distance"] = round(dist_m, 2)

                        last_gps_ts = state.get("last_gps_ts")
                        dt_sec = max(1.0, now_ts - last_gps_ts) if last_gps_ts else 15.0
                        implied_kmh = (dist_m / dt_sec) * 3.6
                        is_plausible = (dist_m <= 200.0) or (implied_kmh <= MAX_PLAUSIBLE_SPEED_KMH)

                        if not is_plausible:
                            _LOGGER.warning(
                                "Device %s ignored GPS jump: %.1fm in %.1fs (%.1f km/h)",
                                imei,
                                dist_m,
                                dt_sec,
                                implied_kmh,
                            )
                        else:
                            if not is_active:
                                if is_manual_locate or dist_m >= 10.0:
                                    state["latitude"] = latitude
                                    state["longitude"] = longitude
                                    if dist_m >= MIN_DISTANCE_FOR_MOVEMENT and not is_manual_locate:
                                        state["totalkm"] += dist_m / 1000.0
                                state["speed"] = 0.0
                                state["runorstop"] = "停止"
                            else:
                                min_move = 15.0 if is_turn_point else MIN_DISTANCE_FOR_MOVEMENT
                                if dist_m > min_move:
                                    state["latitude"] = latitude
                                    state["longitude"] = longitude
                                    state["totalkm"] += dist_m / 1000.0
                                    state["speed"] = speed
                                    state["runorstop"] = "运动"
                                elif speed >= MIN_SPEED_FOR_MOVEMENT:
                                    state["speed"] = speed
                                    if speed >= 3.0:
                                        state["runorstop"] = "运动"
                                else:
                                    state["speed"] = 0.0
                                    state["runorstop"] = "停止"

                            state["last_gps_ts"] = now_ts
            elif not is_active and not is_cmd_ack:
                state["runorstop"] = "停止"
                state["speed"] = 0.0

        # 4. 运动/停止状态跳变
        new_runorstop = state.get("runorstop", "停止")
        if prev_runorstop == "运动" and new_runorstop == "停止":
            state["laststoptime"] = now_ts
        elif prev_runorstop == "停止" and new_runorstop == "运动":
            state["lastruntime"] = now_ts

        # 5. 在线/离线状态跳变
        current_ol = state.get("ol", 1)
        old_ol = state.get("old_ol", current_ol)
        if current_ol == 1 and old_ol == 0:
            state["lastonlinetime"] = now_utc
            state["old_ol"] = 1
            _LOGGER.info("Device %s came back online at %s", imei, now_utc)
        elif current_ol == 0 and old_ol == 1:
            state["lastofflinetime"] = now_utc
            state["old_ol"] = 0
            _LOGGER.warning("Device %s went offline (%s) at %s", imei, state.get("offline_reason"), now_utc)

        if is_cmd_ack and payload.get("cmd") == "set_cfg":
            _LOGGER.info(
                "Device %s confirmed LV cfg: cut=%s rec=%s fly=%s",
                imei,
                state.get("lv_cut"),
                state.get("lv_rec"),
                state.get("lv_fly"),
            )

        new_device_data = self._build_device_data(imei, state)

        if self._coordinator_update_callback:
            await self._coordinator_update_callback(imei, new_device_data)
        else:
            _LOGGER.warning("No coordinator update callback registered for %s.", imei)

        self._schedule_persist_data()

    def _build_device_data(self, imei: str, state: dict) -> dict:
        runorstop = state.get("runorstop", "停止")
        ol = state.get("ol", 1)
        s = state.get("s", 0)
        acc_raw = state.get("acc", 1)
        slp = state.get("slp", 0)

        onlinestatus = "在线" if ol == 1 else "离线"
        shake = "震动" if s == 1 else "静止"
        acc = "车辆启动" if acc_raw == 0 else "车辆熄火"
        gps_fix = "gps已定位" if state.get("f", 0) == 1 else "gps未定位"

        sleep_map = {0: "正常唤醒", 1: "停车休眠", 2: "欠压保护休眠"}
        sleep_mode_str = sleep_map.get(slp, "正常唤醒")
        low_voltage_str = "电瓶欠压" if state.get("lv", 0) == 1 else "正常"

        if ol == 0:
            status = "离线"
        elif slp == 2:
            status = "欠压休眠"
        elif runorstop == "运动":
            status = "行驶"
        elif acc_raw == 0:
            status = "车辆启动"
        elif s == 1:
            status = "震动"
        else:
            status = "停车"

        parking_time_str = ""
        if status != "行驶" and state.get("laststoptime") is not None:
            parking_time_str = self.time_diff(state["laststoptime"])

        lat = float(state.get("latitude", 0.0))
        lng = float(state.get("longitude", 0.0))
        speed = round(float(state.get("speed", 0.0)), 2)
        course = float(state.get("course", 0.0))
        accuracy = state.get("gps", {}).get("accuracy", 0)

        lbs_lat = float(state.get("lbs", {}).get("lat", 0.0))
        lbs_lng = float(state.get("lbs", {}).get("lng", 0.0))
        lbs_map = (
            f"https://apis.map.qq.com/uri/v1/marker?coord_type=1&marker=title:+;coord:{lbs_lat},{lbs_lng}"
            if (lbs_lat != 0.0 or lbs_lng != 0.0)
            else ""
        )

        target_cut = round(self._target_lv_cfg["lv_cut"] / 1000.0, 2) if self._target_lv_cfg else 0.0
        target_rec = round(self._target_lv_cfg["lv_rec"] / 1000.0, 2) if self._target_lv_cfg else 0.0
        target_fly = bool(self._target_lv_cfg["lv_fly"]) if self._target_lv_cfg else False

        dev_cut_raw = state.get("lv_cut")
        dev_rec_raw = state.get("lv_rec")
        dev_cut = round(float(dev_cut_raw) / 1000.0, 2) if dev_cut_raw is not None else None
        dev_rec = round(float(dev_rec_raw) / 1000.0, 2) if dev_rec_raw is not None else None

        return {
            "location_key": str(self.location_key),
            "imei": imei,
            "source_type": "gps",
            "thislat": lat,
            "thislon": lng,
            "accuracy": accuracy,
            "speed": speed,
            "course": course,
            "status": status,
            "deviceinfo": {
                "device_model": "MQTT GPS Tracker",
                "sw_version": "1.3",
                "tid": imei,
            },
            "attrs": {
                "latitude": lat,
                "longitude": lng,
                "speed": speed,
                "course": course,
                "lbslat": lbs_lat,
                "lbslng": lbs_lng,
                "lbsmap": lbs_map,
                "acc": acc,
                "powbatteryvoltage": round(float(state.get("adc", 0)) / 1000.0, 2),
                "low_voltage": low_voltage_str,
                "low_volt_cutoff": target_cut,
                "low_volt_recover": target_rec,
                "device_low_volt_cutoff": dev_cut,
                "device_low_volt_recover": dev_rec,
                "lv_flymode": target_fly,
                "lv_sync_status": self._get_lv_sync_status(state),
                "sleep_mode": sleep_mode_str,
                "csq": int(state.get("csq", 0)),
                "status": status,
                "shake": shake,
                "In1": state.get("In1", 0),
                "In2": state.get("In2", 0),
                "gpsisfix": gps_fix,
                "onlinestatus": onlinestatus,
                "offline_reason": state.get("offline_reason", "正常"),
                "parkingtime": parking_time_str,
                "laststoptime": self.to_date_time_string(state.get("laststoptime")),
                "lastruntime": self.to_date_time_string(state.get("lastruntime")),
                "lastonlinetime": self.to_date_time_string(state.get("lastonlinetime")),
                "lastofflinetime": self.to_date_time_string(state.get("lastofflinetime")),
                "last_update": self.to_date_time_string(state.get("lastupdate")),
                "querytime": self.to_date_time_string(dt_util.utcnow()),
                "distance": state.get("m", 0),
                "serverdistance": state.get("server_distance", 0.0),
                "totalKm": round(float(state.get("totalkm", 0.0)), 2),
                "runorstop": runorstop,
            },
        }

    async def get_data(self):
        if not self._persisted_data_loaded:
            await self._load_persisted_data()

        self.trackerdata = {}
        now_str = self.to_date_time_string(dt_util.utcnow())

        target_cut = round(self._target_lv_cfg["lv_cut"] / 1000.0, 2) if self._target_lv_cfg else 0.0
        target_rec = round(self._target_lv_cfg["lv_rec"] / 1000.0, 2) if self._target_lv_cfg else 0.0
        target_fly = bool(self._target_lv_cfg["lv_fly"]) if self._target_lv_cfg else False

        for imei in self.device_imei:
            device_state = self.state_history.get(imei)
            if not device_state:
                self.trackerdata[imei] = {
                    "location_key": str(self.location_key),
                    "imei": imei,
                    "thislat": 0.0,
                    "thislon": 0.0,
                    "accuracy": 0,
                    "speed": 0.0,
                    "course": 0.0,
                    "source_type": "gps",
                    "status": "未知/离线",
                    "deviceinfo": {
                        "device_model": "MQTT GPS Tracker",
                        "sw_version": "1.3",
                        "tid": imei,
                    },
                    "attrs": {
                        "latitude": 0.0,
                        "longitude": 0.0,
                        "speed": 0.0,
                        "course": 0.0,
                        "lbslat": 0.0,
                        "lbslng": 0.0,
                        "lbsmap": "",
                        "acc": "未知",
                        "powbatteryvoltage": 0.0,
                        "low_voltage": "未知",
                        "low_volt_cutoff": target_cut,
                        "low_volt_recover": target_rec,
                        "device_low_volt_cutoff": None,
                        "device_low_volt_recover": None,
                        "lv_flymode": target_fly,
                        "lv_sync_status": "待同步" if self._target_lv_cfg is not None else "未配置",
                        "sleep_mode": "未知",
                        "csq": 0,
                        "status": "未知/离线",
                        "shake": "未知",
                        "In1": 0,
                        "In2": 0,
                        "gpsisfix": "未知",
                        "onlinestatus": "离线",
                        "offline_reason": "未上报",
                        "parkingtime": "未知",
                        "laststoptime": "未知",
                        "lastruntime": "未知",
                        "lastonlinetime": "未知",
                        "lastofflinetime": "未知",
                        "last_update": now_str,
                        "querytime": now_str,
                        "distance": 0,
                        "serverdistance": 0.0,
                        "totalKm": 0.0,
                        "runorstop": "未知",
                    },
                }
                continue

            self.trackerdata[imei] = self._build_device_data(imei, device_state)

        return self.trackerdata

    async def _load_persisted_data(self):
        async with self._load_lock:
            if self._persisted_data_loaded:
                return
            try:
                persisted_data = await self._store.async_load() or {}
                loaded_history = persisted_data.get("state_history", {})

                for imei, state in loaded_history.items():
                    for time_field in ("t", "lastupdate", "lastonlinetime", "lastofflinetime"):
                        val = state.get(time_field)
                        if isinstance(val, str):
                            try:
                                dt = datetime.datetime.fromisoformat(val)
                                if dt.tzinfo is None:
                                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                                state[time_field] = dt
                            except (ValueError, TypeError):
                                state[time_field] = dt_util.utcnow()

                    if state.get("laststoptime") is None:
                        state["laststoptime"] = dt_util.as_timestamp(dt_util.utcnow())
                    state["latitude"] = float(state.get("latitude", 0.0))
                    state["longitude"] = float(state.get("longitude", 0.0))
                    state.setdefault("gps", {"lat": 0.0, "lng": 0.0, "speed": 0.0, "course": 0.0, "accuracy": 0})
                    state.setdefault("lbs", {"lat": 0.0, "lng": 0.0})
                    state.setdefault("In2", 0)
                    state.setdefault("slp", 0)
                    state.setdefault("lv", 0)
                    state.setdefault("lv_cut", None)
                    state.setdefault("lv_rec", None)
                    state.setdefault("lv_fly", None)
                    state.setdefault("old_ol", state.get("ol", 1))
                    state.setdefault(
                        "offline_reason",
                        "正常" if state.get("ol", 1) == 1 else ("欠压休眠" if state.get("slp") == 2 else "心跳超时"),
                    )

                self.state_history = loaded_history
                _LOGGER.debug("Loaded persisted GPS state for %d devices.", len(self.state_history))
            except Exception as e:
                _LOGGER.error("Error loading persisted data: %s", e)
                self.state_history = {}
            finally:
                self._persisted_data_loaded = True

    def _get_data_to_save(self):
        return {"state_history": self.state_history}

    def _schedule_persist_data(self):
        self._store.async_delay_save(self._get_data_to_save, PERSIST_DELAY_SECONDS)

    async def _persist_data(self):
        try:
            await self._store.async_save(self._get_data_to_save())
        except Exception as e:
            _LOGGER.error("Error saving persisted data: %s", e)

    def get_distance(self, lat1, lng1, lat2, lng2):
        rad_lat1 = math.radians(lat1)
        rad_lat2 = math.radians(lat2)
        a = rad_lat1 - rad_lat2
        b = math.radians(lng1) - math.radians(lng2)
        h = math.sin(a / 2) ** 2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(b / 2) ** 2
        h = min(1.0, max(0.0, h))
        return 2 * math.asin(math.sqrt(h)) * EARTH_RADIUS * 1000.0

    def time_diff(self, timestamp):
        if isinstance(timestamp, (int, float)):
            dt = dt_util.utc_from_timestamp(timestamp)
        elif isinstance(timestamp, datetime.datetime):
            dt = timestamp
        else:
            return "未知"

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)

        result = dt_util.utcnow() - dt
        if result.total_seconds() < 0:
            return "未来时间"

        total_seconds = int(result.total_seconds())
        days, remainder = divmod(total_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)

        parts = []
        if days > 0:
            parts.append(f"{days}天")
        if hours > 0:
            parts.append(f"{hours}小时")
        if minutes > 0:
            parts.append(f"{minutes}分钟")
        if seconds > 0 or not parts:
            parts.append(f"{seconds}秒")

        return "".join(parts)

    def to_date_time_string(self, dt):
        if dt is None:
            return "N/A"
        if isinstance(dt, datetime.datetime):
            return dt_util.as_local(dt).strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(dt, (int, float)):
            return dt_util.as_local(dt_util.utc_from_timestamp(dt)).strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(dt, str):
            parsed_dt = dt_util.parse_datetime(dt)
            if parsed_dt:
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
                return dt_util.as_local(parsed_dt).strftime("%Y-%m-%d %H:%M:%S")
            return dt
        return "未知时间"


class _BaseMQTTControl:
    """按钮与开关共用的 MQTT 下行控制基类"""

    def __init__(self, hass, username, password, device_imei, mqtt_manager):
        self.hass = hass
        self.device_imei = device_imei
        self.mqtt_manager = mqtt_manager

    async def _do_action(self, action):
        if not self.mqtt_manager.is_connected():
            _LOGGER.warning("MQTT not connected for action, attempting reconnect...")
            if not await self.mqtt_manager.connect():
                _LOGGER.error("Failed to reconnect MQTT for action.")
                return False

        command_topic = self.mqtt_manager.get_command_topic()
        _LOGGER.debug("[%s] publish %s -> %s", self.device_imei, action, command_topic)
        return await self.mqtt_manager.publish(action, topic=command_topic)


class DataButton(_BaseMQTTControl):
    """通过 MQTT 发布消息执行按钮动作"""

    async def _action(self, action):
        success = await self._do_action(action)
        return dt_util.now().strftime("%Y-%m-%d %H:%M:%S") if success else "执行失败"


class DataSwitch(_BaseMQTTControl):
    """通过 MQTT 发布消息执行开关动作"""

    async def _turn_on(self, action):
        cmd_map = {"open_lock": "on1", "open_lock2": "on2"}
        cmd = cmd_map.get(action)
        if not cmd:
            return "未知指令"
        success = await self._do_action({"cmd": cmd})
        return dt_util.now().strftime("%Y-%m-%d %H:%M:%S") if success else "执行失败"

    async def _turn_off(self, action):
        cmd_map = {"open_lock": "off1", "open_lock2": "off2"}
        cmd = cmd_map.get(action)
        if not cmd:
            return "未知指令"
        success = await self._do_action({"cmd": cmd})
        return dt_util.now().strftime("%Y-%m-%d %H:%M:%S") if success else "执行失败"
