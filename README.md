# Cloud GPS (云平台 GPS)

将主流车载/电动车 GPS 定位平台及自建 MQTT 定位硬件接入 Home Assistant 的自定义集成。支持实时位置追踪、多坐标系纠偏、逆地理地址解析、车辆远程控制、里程报表、防漂移位置过滤及电动车充电统计。

> [!WARNING]
> **2G 网络退网提示**：近期各地 2G 基站已陆续清退，2G 定位设备信号极差甚至无法上线，新购设备建议直接选择 **4G / 5G** 定位器（如银尔达 Air780EG 或新款 4G 途强设备）。

---

## 支持平台一览

| 平台名称 | 标识符 (`webhost`) | 原始坐标系 | 认证方式 | 特色能力 |
| :--- | :--- | :---: | :--- | :--- |
| **途强在线** | `tuqiang123.com` | WGS84 | 账号 + 密码 | 今日/昨日/本月/今年里程报表、位置过滤、按 IMEI 充电统计、设防/撤防/自动设防/远程控制开关、立即定位 |
| **途强物联** | `tuqiang.net` | WGS84 | 账号 + 密码 | 实时定位、基础车辆状态与里程 |
| **优驾盒子联网版** | `gooddriver.cn` | GCJ02 | 账号 + 密码 | 实时定位、车速、ACC、停车时长、总里程 |
| **高德车机版** | `auto.amap.com` | GCJ02 | 粘贴完整抓包 Raw 报文 | 实时定位、车速、上下线与行停时间 |
| **中移行车卫士** | `cmobd.com` | WGS84 | 微信小程序抓包 Token | 实时定位、车速、ACC、停车时长 |
| **哈啰智能芯** | `hellobike.com` | GCJ02 | 抓包 Token | 实时定位、电量、设防/开锁开关、鸣笛寻车按钮 |
| **小牛电动车** | `niu.com` | GCJ02 | 账号 + 密码 | 实时定位、电量/充电状态、开锁、开启座桶（暂未充分调试） |
| **Macless Haystack** | `macless_haystack` | WGS84 | 服务器 URL + Key JSON | 无网/低功耗场景定位，兼容 AirTag/自制蓝牙信标 |
| **银尔达 / 自定义 MQTT** | `gps_mqtt` | WGS84 | MQTT Broker + 主题 | 实时推送、弯道拐点、LWT+超时双离线检测、无 ACC 休眠、动态欠压阈值下发、DO1/DO2 开关、按设备充电统计 |

---

## 安装方法

### 方式一：HACS 安装（推荐）
1. 在 Home Assistant 中打开 **HACS** → 右上角菜单 → **自定义存储库**。
2. 添加仓库地址：`https://github.com/dscao/cloud_gps`，类别选择 **Integration（集成）**。
3. 搜索并下载 **云平台GPS (cloud_gps)**，完成后**重启 Home Assistant**。

### 方式二：手动安装
1. 下载本仓库代码，将 `custom_components/cloud_gps` 文件夹完整复制到 Home Assistant 配置目录下的 `custom_components/` 中。
2. **重启 Home Assistant**，并**强制刷新浏览器**（`Ctrl + F5` 或清理缓存）。

### 搭配国内地图与轨迹显示
推荐搭配 [gaode_maps](https://github.com/dscao/gaode_maps) 使用，可较简便地在 Home Assistant 中展示国内高德/百度地图及历史行车轨迹。

---

## 基础配置流程

1. 进入 Home Assistant **设置 → 设备与服务 → 添加集成**，搜索 `cloud_gps` 或 `云平台GPS`。
2. 选择对应平台并填写账号、密码/Token 或 MQTT 信息完成添加。
3. **关键步骤**：添加集成成功后，务必点击该集成的 **配置（选项）**，勾选需要启用的设备唯一编号（IMEI / 车辆 ID / 主题）及所需传感器、开关、按钮，保存后才会生成对应实体。
   > 若设备列表为空，说明当前账号下暂无可支持的定位设备，或抓包 Token 已失效。
4. **坐标系设置**：请按上表选择各平台对应的原始坐标系（如途强/中移/MQTT 选 `WGS84`，高德/优驾/哈啰/小牛选 `GCJ02`），集成会自动转换供 HA 地图与逆地理接口使用。

### 逆地理地址解析（可选）
对于原平台未返回中文地址的设备，可在集成选项中选择 **高德、百度或腾讯地图** 的逆地理 API，并填入对应 Key（如开启数字签名则同时填写私钥）。可通过 **触发逆地理地址更新的最小移动距离（默认 50 米）** 控制调用频率，节省 API 额度。

---

## 核心功能说明

### 1. 车辆状态优先级
实体状态及 `status` 属性按以下优先级判定（从高到低，`[]` 表示部分平台/设备不支持时不会出现）：

```text
离线 > [外电已断开 / 欠压休眠] > 行驶 > [钥匙开启 / 车辆启动] > [震动] > 停车
```

### 2. 位置过滤（仅途强在线）
设备静止停放时部分平台仍会持续上报带轻微 GPS 漂移的坐标，导致 Home Assistant `recorder` 数据库产生大量无用记录。
* 在途强在线 **通用设置** 中可配置 **位置过滤(米)**（范围 `0 ~ 10000`，默认 `0` 关闭）。
* 当新坐标与上次已发布坐标的球面距离小于该阈值时，跳过 `device_tracker` 状态写入与逆地理查询，有效降低磁盘写入。

### 3. 单设备充电统计（支持途强在线与 `gps_mqtt`）
进入集成 **配置 → 单设备充电统计设置**，可针对同一账号下的不同 IMEI 分别配置，互不干扰：
* **预计充电周期（天）**：填 `0` 为关闭（**燃油车请务必设为 `0`**，避免发电机电压干扰）；电动车建议填略大于平时最长充电间隔的天数（如 3～5 天一充填 `7`）。开启后自动生成 **上次充满电时间**（`charge_duration`）与 **距上次充满电行驶距离**（`charge_distance`）两个传感器。
* **满电判定电压阈值（V）**：
  * **填具体电压（推荐）**：静止状态下电压达到阈值即进入充满会话，拔电电压回落或起步骑行后锁定本次充满时刻并重置已行驶里程，可自动过滤骑行能量回收（EBS）造成的瞬时电压尖峰。
  * **填 `0`（自动峰值模式）**：在设定周期窗口内自动选取静止最高电压作为充满基准点（相同最高电压优先取最新时间）。

**常见电动车电池组满电阈值参考**（建议比充电器实测最高电压低约 `2V`）：

| 电池类型 | 常见充满截止电压 | 建议满电判定阈值 (`charge_full_voltage`) |
| :--- | :---: | :---: |
| **16 串磷酸铁锂（40135 / 51.2V）** | 57.6V ～ 58.4V | `55.5` ～ `56.0` V |
| **20 串磷酸铁锂（64V）** | 72.0V ～ 73.0V | `69.5` ～ `70.5` V |
| **13 串三元锂（48V）** | 54.6V | `53.5` ～ `54.0` V |
| **17 串三元锂（60V）** | 71.4V | `69.5` ～ `70.5` V |
| **48V / 60V / 72V 铅酸** | 58.4V / 73.0V / 87.6V | `55.5` / `69.5` / `83.5` V |
| **12V / 24V 燃油车** | 发电机 14.4V / 28.8V | 周期填 **`0`**（关闭） |

---

## 各平台接入指南

### 银尔达 Air780EG / 自定义 MQTT (`gps_mqtt`)
* **添加配置格式**：
  * **用户名**：`server||username||password||clientID`（支持 `tcp://` 与 `ssl://` 前缀，末尾 `||clientID` 可省略；**切勿与定位器使用相同 ClientID**，否则双方会互相踢下线）。
  * **密码**：设备数据上报的 MQTT 订阅主题（例如 `/gps/860670123456789`）。下行控制指令默认发送至 `<订阅主题>/command`。
* **后台任务参考**：[银尔达 DTU 后台任务讨论帖](https://bbs.hassbian.com/forum.php?mod=redirect&goto=findpost&ptid=27190&pid=664217)。
* **上下线检测**：
  * 推荐在 DTU 平台配置 MQTT 遗嘱（Will Topic 与数据主题一致，Payload 填 `{"ol":0}`，关闭 Retain，KeepAlive 建议 `45~60` 秒），集成内置 5 秒重连防抖，避免 4G 闪断误报离线。
  * 若使用巴法云等不支持标准遗嘱的 Broker，集成会自动启用服务端心跳超时兜底检测（活跃态 5 分钟 / 停车态 70 分钟自动判离线）。
* **动态欠压保护**：在 `gps_mqtt` 通用选项中可设置 **欠压保护阈值（V）** 与 **恢复电压（V）**，支持 12V/24V/48V/60V/72V 等任意电压；保存后自动通过 `{"cmd":"set_cfg", ...}` 下发同步至设备。
* **JSON 协议字段速查**：
  * **设备上行示例**：
    ```json
    {
      "t": 1798825591,
      "ol": 1,
      "gps": { "lat": 33.230416, "lng": 121.473701, "speed": 32.5, "course": 180.0, "accuracy": 8.0 },
      "lbs": { "lat": 33.2301, "lng": 121.4735 },
      "adc": 53600,
      "acc": 1,
      "s": 0,
      "f": 1,
      "slp": 0,
      "lv": 0,
      "csq": 22,
      "In1": 0,
      "In2": 0
    }
    ```
  * **HA 下行指令**：`{"cmd":"dw"}`（立即唤醒定位）、`{"cmd":"reboot"}`（重启）、`{"cmd":"on1"}`/`{"cmd":"off1"}`（DO1）、`{"cmd":"on2"}`/`{"cmd":"off2"}`（DO2）、`{"cmd":"onoff2"}`（DO2 1 秒点动）、`{"cmd":"set_cfg","lv_cut":46500,"lv_rec":48800,"lv_fly":0}`（同步欠压阈值，单位 mV）。

### 高德车机版 (`auto.amap.com`)
* 抓包获取车机定位请求后，在密码框中**直接粘贴完整的 HTTP Raw 请求报文**，集成会自动无损提取 URL 路径、Header 与 Body 并封装保存。

### 中移行车卫士 (`cmobd.com`)
* 通过微信「中移行车卫士」小程序抓包获取接口 `token`，在集成配置中填入密码栏即可。

### 哈啰智能芯 (`hellobike.com`)
* 参数获取参考：[louliangsheng/hellobike](https://github.com/louliangsheng/hellobike)（注：新版 App 抓包限制较严，应该是无法抓包了）。

### Macless Haystack (`macless_haystack`)
* 服务部署参考：[lovelyelfpop/macless-haystack](https://gitee.com/lovelyelfpop/macless-haystack)。
* 兼容 [generate_keys.py](https://gitee.com/lovelyelfpop/macless-haystack/blob/master/generate_keys.py) 与 [一键刷机工具](https://gitee.com/lovelyelfpop/macless-haystack/issues/IC03GF) 生成的 JSON 文件。
* **建议**：接入 HA 前先在项目自带的 Web 页面验证 JSON 能否正常拉取到位置，确认无误后再配置；该方案更适合电源受限、对实时性要求不高的追踪场景。

---

## 常见问题排查

* **添加集成后看不到任何实体？**
  请进入集成的 **配置 → 通用设置**，勾选 **启用的设备唯一编号** 以及需要显示的传感器/开关/按钮后提交保存。
* **途强在线开启位置过滤后，实体长时间不更新？**
  此为正常现象。车辆静止或位移小于设定米数时，为保护数据库会跳过状态写入，车辆实际移动超过设定阈值后会立即恢复更新。
* **电动车充完电后，充电统计一直显示“等待首次充满”？**
  请检查实测充满最高电压是否达到设定的 `满电判定电压阈值`（不同设备 ADC 分压可能存在 0.3V～1V 误差），可适当将阈值下调 1V～2V 或设为 `0` 使用自动峰值模式。
  
## 效果截图

<details>
<summary>点击展开查看示例截图（点击图片可看原图）</summary>
<br />

<p>
  <img src="https://github.com/dscao/cloud_gps/assets/16587914/fb3d9a8b-b7f3-48ea-92be-a37c72b62c41" alt="11" width="260" />
  <img src="https://github.com/dscao/cloud_gps/assets/16587914/e9917c31-80d6-466c-9ad3-f234f939276a" alt="12" width="260" />
  <img src="https://github.com/dscao/cloud_gps/assets/16587914/adfec487-8eb7-48ba-b9e9-629cca131c3a" alt="13" width="260" />
  <img src="https://github.com/dscao/cloud_gps/assets/16587914/f58a39f1-e5a0-4be0-8f79-baa612761d53" alt="14" width="260" />
  <img src="https://github.com/user-attachments/assets/465cf494-c24e-4dac-a7cb-b85e59337fd1" alt="PixPin_2025-05-29_15-04-33" width="260" />
  <img src="https://github.com/user-attachments/assets/3ec7d828-84b1-4f2a-8105-9358fa9846b5" alt="PixPin_2025-05-29_15-06-23" width="260" />
  <img src="https://github.com/user-attachments/assets/0e7d46ef-46ef-4f71-9ebb-a06f92472d6b" alt="PixPin_2025-05-29_15-07-31" width="260" />
</p>

</details>
