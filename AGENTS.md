# 顺路罗盘 EnRoute — Agent 工作指引

顺风车接单决策助手：本地/局域网多用户 Web 工具（用户名密码登录，详见「登录与多用户」），界面、注释、文档全中文。三块核心功能：可达性等值线、候选订单对比、行程插入代价（含插入等高线）。`README.md` 的「功能」表就是产品规格，改功能时同步更新它。

## 目录

- `backend/` — Python `>=3.11`（venv 由 uv 管理）/ FastAPI / SQLAlchemy / SQLite。一律用 `uv run`，不要用系统 python/pip
  - `app/api/` 路由，每个 `APIRouter(prefix="/api")`，在 `main.py` 注册；`app/schemas.py` Pydantic 入参
  - `app/services/` 业务逻辑；`app/services/providers/` 服务商适配层；`app/models.py` ORM
  - `app/security.py` 密码/token；`app/deps.py` 登录依赖（`get_current_user` / `require_admin`）；`app/migrations.py` 启动补列迁移
  - `app/tests/` pytest：纯函数、离线，不碰真实 API 和数据库（`test_auth.py` 用内存 SQLite + TestClient，同样离线）
- `frontend/` — Vue 3 + Vite 5 + TypeScript + Element Plus + Pinia + Leaflet
  - `src/api/index.ts` 全部后端调用；`src/types/index.ts` 接口数据类型
  - `src/map/` 地图适配层；`src/components/`、`src/views/`、`src/stores/`
- `backend/data/enroute.db` — SQLite 单文件（已 gitignore）

## 常用命令

```bash
cd backend && uv run pytest                                # 单测，离线，约 2s
cd backend && uv run uvicorn app.main:app --port 8000      # 默认监听 0.0.0.0
cd frontend && npm run typecheck                           # vue-tsc --noEmit
cd frontend && npm run build                               # typecheck + vite build
cd frontend && npm run dev                                 # :5173，host: true，/api 代理到 127.0.0.1:8000
```

- 改完后端跑 `uv run pytest`，改完前端跑 `npm run typecheck`。README 里的测试数量可能滞后，以实际输出为准。
- 项目没有 eslint / prettier / ruff / mypy 配置，不要自行引入，风格跟随周边代码。

## 架构边界（改动前必读）

### 登录与多用户

- 除 `/api/auth/*`（注册/登录/注册信息探测）与 `/api/health` 外，全部接口在 `main.py` 以 `dependencies=[Depends(get_current_user)]` 统一要求登录；登录态走 `Authorization: Bearer <token>`（前端 token 存 localStorage `enroute.auth.token`，服务端只存 SHA256 哈希，30 天滑动续期）。
- **数据隔离**：places / ride_orders / analyses / insert_contours 按 `user_id` 隔离（写过滤必须带 `user_id == user.id`，跨用户一律 404）；成本/时段 settings 存 `users.settings`（每用户）；任务带 `owner_id`，查询校验归属。分析/等高线**指纹包含 user_id**。
- **全局配置**：服务商凭据与 defaults（数据源/瓦片源/城市）仍是 `config_kv` 一套，`PUT /api/config` 仅管理员（`require_admin`）；普通用户读 `/api/config` 是允许的（前端显示要用，key 已掩码）。
- **注册规则**（`services/auth_service.py`）：首个注册账号自动成为管理员并**继承全部无主（user_id 为 NULL）存量数据**；之后按注册模式 open / invite / closed 控制（存 `config_kv["auth"]`，默认 closed），invite 需核销有效邀请码。
- 改动用户/会话/注册相关逻辑时跑 `test_auth.py`；新增需要登录态的接口记得挂 user 依赖。

### 坐标口径

全链路内部统一 **GCJ02** `(lng, lat)`：数据库、API、Provider、前端 store/view 都是。只在边缘转换，业务逻辑里不要出现坐标转换：

- 后端 `services/coord_transform.py`（百度 API 进出；与前端 `utils/coordTransform.ts` 同算法镜像）
- 前端 `map/tileSources.ts` 的 `toDisplay` / `toCanonical`（天地图/OSM 瓦片转 WGS84，百度瓦片转 BD09）

### Provider 层（`services/providers/`）

契约写在 `base.py` 顶部 docstring，动之前先读：

- `route()` 只返回**静态/平峰**耗时。禁止在 Provider 内做时段缩放，缩放统一在 `routing_service`，缓存才能跨时段复用。
- 能力用 `Capabilities` 声明（实时路况 / 高速费金额 / POI），`supports_avoid` 标记是否支持避开收费/轮渡/高速。
- 一律通过 `factory.create()` / `factory.resolve()` 取实例：实例按凭据缓存，QPS 限速器靠它跨请求生效。`resolve` 的 auto 链是 高德 → 百度 → 腾讯 → mock（演示模式，直线估算）。
- 个人 key 限流 3~5 QPS：请求必须走 `_get_json_retry`（本地匀速 + 限流退避重试），不要绕开限速器。
- `ProviderError` 由 `main.py` 全局转成 HTTP 400 `{"detail": str}`。

### 路线管线

API → `routing_service.route_scaled()`（缓存 → Provider → 时段缩放 → 轮渡等待 → 避让元数据）。业务代码不要直接调 `provider.route()`；等值线采样用 `make_route_fn()`。

### 缓存与持久化

- `route_cache`：key 含 `CACHE_VERSION`。改了缓存结果的结构或语义就递增它，否则旧行最长残留 24h（实时结果 5min）。时段缩放与轮渡等待**不进缓存**。
- 可达性 / 插入等高线结果按参数指纹存 `analyses` / `insert_contours`，同指纹直接返回缓存，`force` 才重算。调阈值走 `.../recontour`（用已存网格重建，零 API 调用），不要为了改阈值重跑路线。
- 任务（`services/jobs.py`）是**内存态**，前端 `pollJob` 轮询 `GET /api/jobs/{id}`（校验 `owner_id` 归属），后端重启即丢。
- **没有 Alembic**：启动时 `create_all` 只建新表；给已有表**加列**走 `migrations.py`（PRAGMA 检查 + ALTER TABLE，幂等），更复杂的结构变更需手动处理并告知用户。
- SQLAlchemy JSON 列原地修改必须 `flag_modified(row, "col")` 才会落库。

### 前端

- SFC 统一 `<script setup lang="ts">`。`components.d.ts` / `auto-imports.d.ts` 由 unplugin 生成，不要手改。
- Element Plus 组件在模板里自动按需引入；`ElMessage` / `ElMessageBox` 要显式 `import ... from 'element-plus'`，样式已在 `main.ts` 引入。
- 新增接口先在 `src/types/index.ts` 补类型，再在 `src/api/index.ts` 加封装。
- 地图只通过 `MapContainer.vue` → `MapAdapter`（`src/map/adapter.ts`，Leaflet 默认 / 高德 JSAPI 可选）：覆盖物用 `renderAll(OverlaySpec[])` 声明式全量渲染，视图里不要直接操作 Leaflet / AMap 对象。地图点选走 `src/map/pickManager.ts`（同一时刻只有一个活跃点选）。
- 用户偏好持久化用 `localStorage`，键名 `enroute.<页面>.<项>`。
- 移动端断点 `<768px`（`styles.css`），新 UI 要保持响应式。

## 代码约定

- 后端 app 内用相对导入，服务模块惯用别名：`from . import cost as cost_svc`、`jobs as jobs_svc`、`traffic as traffic_svc`；测试用绝对导入 `from app.services...`。
- 字段单位：耗时秒 `duration_s`、距离米 `distance_m`、金额元 `*_yuan`，只在展示层换算。
- 提交信息中文。

## 用户已确认的产品 / UI 要求

- **时间显示**：≥60 分钟用 `H:MM`（如 `1:30`），不要 `1.5 小时`；同一区间不混排单位（写 `50–60 分钟` 或 `1:00–1:10`）。等值线相关用 `ReachabilityView.vue` 的 `fmtTimeMinutes` / `fmtMetric` / `fmtBand`（注意 `utils/format.ts` 的 `fmtDuration` 仍是「X 小时 Y 分」）。
- **可达性 / 等高线地图**：等值线带数值标注；悬停显示光标所在**区间**（如「30–35 分钟」）；阈值与采样半径用「最大值 + 分度滑块」，不用逗号分隔文本。悬停取值用 `sampleAt` 从已存网格本地插值（`result.grids`），不要在 mousemove 里调后端。
- **插入等高线**（`InsertContourView` / `services/insert_contour.py`）：走廊以最优驾车路线为轴，不是起终点直线；用分层设色等高线色带，不是方形色块或热力格；靠近路线绿（代价低）、边缘红；各圈 `fillOpacity` 一致。
- **顺风车计价刻意从简**：订单收入由用户手填，只用 `rideshare_price_per_km` 做参考单价。不要主动做平台阶梯价、拼座分成等复杂计价。
- **多用户形态（2026-11 确认）**：首个注册者为管理员；管理员可切换 开放注册 / 邀请码注册 / 关闭注册；服务商 key 为系统统一配置（全局一套，管理员维护）；成本/时段设置每用户独立；存量数据由首个注册账号自动继承，导出/导入作为备份手段（导出已含分析记录）。不要主动加用户角色细分、跨用户共享地点/订单等更重的方案。

## 运行调试注意

- 后端 dev server 的启动方式会变（裸 uvicorn 无 `--reload`，或 VS Code debugpy 带 `--reload`）。改完后端代码先 `lsof -iTCP:8000 -sTCP:LISTEN`，再 `ps -o command= -p <pid>` 看有没有 `--reload`：有就等 1~2 秒自动重载，没有才需要重启。端口上有两个 python 进程是正常的（reloader + worker）。不要擅自杀掉用户正在跑的服务。
- 服务商凭据存在数据库 `config_kv`（设置页维护，管理员专用），不在 `.env`。真实 key 是用户的个人 key，配额有限：测试和验证一律用 `MockProvider` 或打桩，不要打真实 API。
- `config.py` 直接读 `os.environ`，项目没有 dotenv 加载。`.env.example` 写着复制为 `.env` 生效，但实际要 `uvicorn --env-file .env` 或在命令行传入。
- `.v2c/`、`.video_agent/` 是工具产物，不是项目代码。
