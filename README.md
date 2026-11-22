# 顺路罗盘 EnRoute 🧭

**顺风车接单决策助手** —— 家和公司距离远，通勤路上接顺风车单才能覆盖油费。顺路罗盘帮司机回答三个问题：

1. **哪些地方值得接单？** —— 可达性等高线分析（等时间线 / 等距离线 / 等成本线）
2. **多单选哪单？** —— 候选订单全维度对比选优（绕行 / 油费 / 高速费 / 净收益 / 接客截止）
3. **顺路捎一程值不值？** —— 在原行程两点间插入途经点的代价评估

## 功能

| 页面 | 说明 |
|---|---|
| **地点** | 家 / 公司 / 商场等常用点的增删改查，地图点选或 POI 搜索定坐标 |
| **可达性** | 从某地点出发的等时间线（默认 15/30/45/60 分钟）、等距离线、等成本线；出发时间可选"现在"（实时路况）或指定时刻（按时段系数折算）；点击地图任意点反查 时间/路程/成本；**分析结果持久化，秒开，仅显式"重算"才调 API**；等值线阈值调整零成本重绘 |
| **订单对比** | 输入原计划行程（起点/终点/出发时间）+ 候选订单（上下车点、独享/拼座、收入、高速费承担方式、到达乘客出发点的截止时间），输出每单的绕行距离/时间、油费增量、高速费分担、净收益、每小时净收益、接客截止可行性与最晚出发时间，按所选优先级排序并给出推荐 |
| **插入行程** | 在原行程两点间插入 1~2 个途经点，直达 vs 插入后的 时间/路程/成本 变化（灰虚线/蓝线对照） |
| **设置** | 服务商凭据与自检、显示引擎与瓦片源、车辆能耗与油价（成本按你提供的参数计算）、时段路况系数（工作日/周末 24 小时，可编辑）、数据导出/导入 |

## 地图数据服务商

路径规划、地理编码、POI 搜索走统一 Provider 抽象层，**内部统一 GCJ02 坐标口径**。任一服务商的 Web 服务凭据就绪即出真实数据；全未配置时进入**演示模式**（直线估算，界面明确标注），可完整体验全部流程。

| 服务商 | 实时路况 | 高速费 | POI 搜索 | QPS 限速 | Web 服务凭据 |
|---|---|---|---|---|---|
| 高德 | ✓ | ✓ 金额 | ✓ | 3（实测个人 key 档） | `ws_key`（v5 direction/driving） |
| 百度 | 部分 | 收费里程估算 | ✓ | 5 | `ws_ak`（direction/v2，需配 IP 白名单） |
| 腾讯 | — | —（时段系数补） | ✓ | 4 | `ws_key`（direction/v1，**需在控制台开启 WebServiceAPI**） |
| 演示 | — | 本地估算 | — | — | 无需 |

> 个人开发者 key 普遍限流 3~5 QPS：内置了按 QPS 匀速发请求 + 限流退避重试，一次可达性分析（48 次规划）约 20 秒完成，结果持久化后不再调用。

凭据字段里的 **JSAPI key 仅用于前端地图显示**（可选引擎），与规划数据解耦。

### 申请指引（个人开发者均免费）

- **高德**：[开放平台控制台](https://console.amap.com/dev/key/app) 创建应用 → 添加 Key：① 服务平台选「Web服务」（用于后端规划/搜索）；② 选「Web端(JS API)」得 key + 安全密钥（仅前端显示引擎用）
- **百度**：[百度地图开放平台](https://lbsyun.baidu.com/apiconsole/key) 创建「服务端」类型 AK（应用配置里把服务器 IP 加入白名单）
- **腾讯**：[腾讯位置服务控制台](https://lbs.qq.com/dev/console/key/manage) 创建「WebServiceAPI」key（启用 WebServiceAPI + JSONP 域名白名单按需配置）
- **天地图**（仅瓦片源需要）：[天地图控制台](https://console.tianditu.gov.cn/api/key) 免费申请浏览器端 `tk`

### 显示引擎与授权成本

- **Leaflet + 瓦片（默认）**：免 SDK 商用授权。瓦片源可切换：高德 / 腾讯 / 百度（非官方瓦片，更新稍慢）、**天地图（官方免费，合规推荐）**、OSM
- **高德 JSAPI（可选）**：需要 JSAPI key；个人非商业用途免费，商用需商业授权，请自行评估
- 各家免费配额（个人开发者认证后）对单人使用绰绰有余；一次可达性分析约 48 次规划调用，结果持久化后重复分析零调用

## 架构

```
backend/                    Python 3.11+ / FastAPI / SQLAlchemy / SQLite / uv
└── app/
    ├── api/                config / places / orders / routing / analysis / compare / data
    ├── services/
    │   ├── providers/      ★ 服务商适配层：base + amap + baidu + tencent + mock + factory
    │   ├── coord_transform.py   GCJ02/WGS84/BD09 转换（与前端同算法镜像）
    │   ├── time_model.py        时段路况系数（默认早晚高峰，可编辑）
    │   ├── cost.py              油费 / 高速费 / 净收益 纯函数
    │   ├── isochrone.py         极坐标采样(16方向×N圈) → 插值网格 → 等值线
    │   ├── contour.py           Marching Squares（极坐标网格闭合处理）
    │   ├── compare.py           订单对比编排 / 插入行程分析
    │   ├── route_cache.py       路线结果持久化缓存（实时 5min / 其余 24h TTL）
    │   └── jobs.py              异步任务与进度（前端轮询）
    └── tests/              pytest：成本 / 时段 / 等值线 / 坐标 / Provider 解析

frontend/                   Vue 3 + Vite 5 + TypeScript + Element Plus + Pinia + Leaflet
└── src/
    ├── map/                MapAdapter（Leaflet 默认多瓦片源 / AMap JSAPI 可选）+ 全局点选管理
    ├── components/         MapContainer / PlacePicker / TimeFactorEditor / ProviderBadge ...
    ├── views/              Places / Reachability / Compare / Insert / Settings
    └── utils/coordTransform.ts   （复用自 vibe_route，含境外守卫）
```

数据存储：SQLite 单文件 `backend/data/enroute.db`（已 gitignore），无账号体系；设置页可导出/导入 JSON 备份。

## 运行

```bash
# 后端（首次 uv sync 自动装依赖）
cd backend
uv sync
uv run uvicorn app.main:app --port 8000   # 默认监听 0.0.0.0

# 前端
cd frontend
npm install
npm run dev        # 默认 host: true，局域网可访问
```

### 局域网访问

- 前端已配置 `server.host: true`：局域网设备访问 `http://<本机IP>:5173` 即可，页面内 `/api` 由 vite 代理转发到本机后端，**后端无需对局域网开放**（服务商 key 不出本机更安全）
- 后端默认也监听 `0.0.0.0`（可用环境变量 `ENROUTE_HOST=127.0.0.1` 收回），如需直连 `:8000` 而 macOS 防火墙拦截了 python，点系统弹窗「允许」，或执行：
  ```bash
  sudo /usr/libexec/ApplicationFirewall/socketfilterfw --add "$(pwd)/backend/.venv/bin/python" --unblockapp
  ```
- 查看本机局域网 IP：`ipconfig getifaddr en0`

测试与构建：

```bash
cd backend && uv run pytest            # 26 个单测
cd frontend && npm run typecheck       # vue-tsc
```

## 使用建议

1. 首次进入先到**设置页**填好车辆能耗/油价——成本计算完全按你提供的参数
2. **地点页**添加家/公司（预置按钮 + 地图点选补坐标）
3. **可达性页**选起点开始分析；调阈值用「应用阈值」（零 API 成本）；重算才真正调 API
4. **订单对比页**录入平台上的候选单（收入按平台报价填），选择优先级后运行对比
5. 拿到服务商 key 后填入设置页并点「自检」，即可切换到真实数据

## 路线图（后续可选）

- 多段插入的顺序优化（TSP 小规模求解）
- 分析结果的时段对比视图（早高峰 vs 平峰等值线叠加）
- 接单历史记录与净收益统计
- 移动端适配 / PWA
