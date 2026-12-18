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

## 顺风车订单采集工具（tools/order_watch，当前主力）

- 独立小工具（uv + Python 3.13），Mac 有线驱动 iPhone 全自动翻订单：ipb（CoreDevice HID，装在 `~/.local/bin/ipb`）发触摸 + `devicectl` 原生截屏（1170×2532）+ macOS 自带 Vision OCR + SQLite。运行 `cd tools/order_watch && uv run order-watch --help`（子命令 doctor / harvest / monitor / geocode / report / audit / watch / notify / stats / parse-samples）。
- 四个平台适配层（`AppTemplate` 基类在 `appbase.py`，各平台一份）：hellobike（最成熟，trip/tongcheng/kuacheng/route 四来源）、dida（shinei/kuacheng/route/trip，跨城页有「优选合拼」聚合卡要跳过，路线芯片上的「开启自动抢单」胶囊是高危）、didi（shinei/kuacheng/route/trip，卡片上「邀请同行」、底部「候补接单」高危）、amap（shinei/kuacheng/route/trip，详情返回用边缘手势，首页也有「正在寻找顺路乘客」卡不能当 owner 特征）。`--app` 选平台（逗号分隔可选多个，顺序逐个采集/监控）；harvest 开始时强制回桌面冷启动目标 App（各家列表页长得像，不能靠页面特征认 App）。
- **行程页（trip，2026-12-17 四家适配）**：入口都是车主侧页面顶部自己的行程卡（点「正在寻找(顺路)乘客」标题行）。版式与坑：嘀嗒=「自选单/合拼单」Tab + 卡片与普通卡同构（锚点行尾带 %顺路），行程卡里的「自动抢单」开关是高危区，**空态返回会弹「开启自动抢单」挽留弹窗**（只点左半「仍要返回」，危险区只封右半）；滴滴=卡片锚点行「70%顺路 今天19:00-19:15」（% 与时间同行被 OCR 拆两段，同 y 兜底合并），目标单之外还有无 % 的「其他区域推荐单」（不套顺路度门槛），**右上胶囊文案会轮播**（「开启自动抢单」↔「黑科技 更高效」）、标题也随状态变（「选择乘客邀请同行」「正在努力寻找顺路乘客」），classify 只能靠「预约返程+过滤限行订单」或吸顶标题「寻找顺路乘客」；高德=顺路度行与时间行**拆成两行**（锚点是「今天 21:15」，% 和距离回看锚点上一行合并，时间可无区间），筛选行「时间筛选」是行程页独有特征（普通列表是「区/县」），行程页**边缘手势无效**要用左上箭头。通用防护：trip 来源解析时锚点行含「→」（行程条/行程卡行）一律跳过。
- 嘀嗒/滴滴/高德的顺路度普遍 55%~70%：harvest 默认门槛 80% 时 trip 页常整屏被拦属正常，要看数据就降 `--min-match`。OCR 新坑（已修）：圆点偶尔读成「。」（已加进 DOT_RE/clean_place）；「15:45 65%顺路」粘连成「4565%顺路」（match_pct >100 取模还原）。哈啰冷启动/扫描途中会概率弹「天降大红包」领券弹窗（classify=popup_promo，关闭 × 在「立即领取」按钮下方 (0.499,0.758)——「立即领取」含禁词绝不能点）；模板 `dismiss_popup` 钩子供 navigator 在 sweep 途中关弹窗后继续，不放弃本来源。**列表到底检测有双保险**：文字标记（到底了/没有更多/暂无更多）+ 内容签名兜底（哈啰的「没有更多新单」被「自动听单」悬浮条遮挡成 OCR 碎片认不出）——滚动后卡片集完全不变、连续两屏相同即视为到底，monitor 的 full_scan 也不例外（以前会划满 14 屏）。
- 采集模式 `--modes`（monitor 为 `--source`，均支持逗号分隔多选）：trip=已发布行程的顺路订单页；其余=各平台自己的推荐列表（同城/跨城/常用路线）。**常用路线（route）自动逐芯片采集**（2026-12-17 四家适配）：四家 route 页都是「路线芯片 + 当前路线的顺路单列表」，只点 Tab 会漏掉其它路线——`AppTemplate.route_chips`（各家用一条 `_CHIP_RE` 匹配芯片标签：哈啰=名字+时刻/被裁芯片的「…」尾巴、嘀嗒=路线N、滴滴=…出发、高德=名字+时刻）在 Tab 行之下 0.15 屏高的带内发现芯片，navigator/monitor 逐个点芯片各扫一遍（monitor 指纹取并集）。坑：哈啰滚动后会**收起芯片行**（切换前要滑回顶部，滑过头会回到车主页——滑动与探测交替）；滴滴 route 点 Tab 后停在 owner 视图（芯片在屏幕下方，且贴底缘的芯片 y>0.90 不能点，先翻下来）；嘀嗒行程页与 route 页共用「自选单/合拼单」列表（trip_list 判定要排除有「路线N」芯片的页）；高德「常用路线订单」Tab 文字中心与「刷新」悬浮钮危险区重叠（Tab 定位 x 钳制 0.75）+ 点 Tab 后要预滚到列表区（否则行程卡被解析成垃圾锚点）。芯片起终点概要行靠噪声表（箭头/「一」）排除。来源是语义 id，`cli.resolve_modes` 按平台自动映射/跳过——哈啰的市内叫 tongcheng、其余平台叫 shinei，勾「同城」两者通吃；平台不支持勾选的来源就整段跳过并提示（每个平台×来源一个独立会话，动态统计按会话分组才正确）。网页端工具面板的平台/行程类型多选勾选即传 `apps`/`modes`/`sources` 数组，后端拼逗号串。
- **两条产品规则（用户确认 + 2026-12-17/18 放宽）**：① 顺路度 ≥80%（`--min-match`）才看，只对显示百分比的平台/来源生效；② 详情只是补救——触发条件（`appbase.needs_detail`）= 起终点文本**含省略号**（`is_truncated` 全文匹配：尾部 App 截断、或中段被掐的「江苏第二师范…湫校区」，2026-12-18 用户反馈补充）**或缺主价（悬浮条遮挡，此前不进导致大量价格未知）或地名只有区县/商圈级（`place_coarse`，进详情拿完整地址）**；字段齐全的完整单不进；`--no-details` 可全关；`--min-match` 门槛在详情判断之前生效。**验证/试运行一律加 `--no-details`**，别一单一单进详情。
- **残卡 / 串卡 / 跨年 / 遮挡（2026-12-18）**：屏幕底缘残卡（`is_cut_card` 起终点双缺）直接不落库；**轻滑补全**两种触发——贴底只缺终点（锚点 cy>0.72）、或卡与悬浮件（悬浮条/刷新钮，`card_occluded`，底部 Tab 不算）相交且缺价/缺终点——每来源 ≤3 次，滑动 ~30% 屏高错开固定件，完整版以新指纹入库、半卡由会话末 merge_partials 合并。详情进页后必须**内容复核**（`appbase.detail_matches`：时刻 + 双侧地名——剥「南京｜江宁区」前缀后前 6 字一致 / 前 4 字互相包含 / 尾部 3 字互相包含任一；卡侧空=补全场景放行），不符记 `detail_state='mismatch'` 不覆盖——曾发生邻单详情覆盖 origin_full 导致上车点定位跟着错。**详情地址从地图标注补全**（`augment_place_from_labels`）：一些 App 详情页文字地址本身就掐断（「南京工…（仙林校区）附近」），但上半屏地图渲染着完整地名标注且被 Vision 读成普通行——地址含截断符（… 或中文间单点）时，用「头部后缀开头 + 包含尾部 + 更长」的匹配从详情 OCR 行（含相邻两行拼接）找回全名，真机案例：「柏宜轻居（南京.吾悦广场店）→（南京河西万达吾悦广场店）」。过期月日 +1 年后落在 60 天内才认（12 月中的「1月1日」是跨年未来单，此前整卡漏采）。
- 硬边界（`safety.py`）：绝不点击接单/抢单/邀请/确认类文字；危险区按页面+平台区分（详情页底部大按钮、悬浮条、底部 Tab、卡片上的同行按钮、嘀嗒行程卡的抢单开关区）；每次点击前重新截图复核（页面类型 + 目标文字仍在，或 relocate 重定位）；会话点击上限 + 连续无变化熔断。改导航/解析逻辑先跑 `uv run pytest`（46 个离线测试）。
- **设备状态与网页端运行体验**：harvest 与 monitor 开始都**冷启动目标 App**（monitor 曾不冷启动，手机停在别的平台时「长得像」的列表页会骗过 ensure_owner、在错误的 App 上跑）；开跑前 `wait_for_unlock` 检测锁屏并等待解锁（最长 120s，日志有明确提示）；iOS **不允许**外部改「自动锁定」设置——monitor 轮间长休眠分块（每 20s 在刘海/状态栏区 (0.5,0.015) 轻触保活重置熄屏计时，不改设置也就无需还原），harvest 动作密集本身不熄屏；截屏失败统一包成 DriverError，CLI 捕获后用 `drv.is_connected()` 区分——断开则提示「重新插好 USB 线」并以**退出码 3** 结束（锁屏超时=退出码 4），前端 pollStatus 对 3/4 有专门的错误提示。**卡死恢复（2026-12-18）**：采集/监控途中手机可能被**推送横幅截胡**带去微信等别的 App（观察与点击之间横幅恰好滑出，点中横幅=深链跳走）——`guarded_tap`/`visit_detail` 点击前检测横幅在屏（平台推送或「微信」字样）就等 3.5s 收起再点/跳过；四家 ensure_owner 对 unknown 分支回桌面重启时**打日志记录屏上文本**（下次卡死可从日志直接定位卡在哪），连续 3 次「启动页/稀疏页面」判定也强制重启（微信等内容稀少的页面会被误判成启动页只 sleep 不动作）；monitor 归位失败后再强制回桌面冷启动**重试一次**才结束。
- **订单动态监控（实验）**：`uv run order-watch monitor --app X --source trip --sweeps 10`——每轮全列表到底（full_scan），轮次指纹快照存 `sweeps` 表；统计见 `dynamics.py`（宽松键匹配：出发时间+价格+地名前 6 规范字，抗 OCR 抖动幻影换血）。**`--interval` 默认 0 = 连续监控**（轮次背靠背不等待；设了间隔才分块休眠并每 20s 轻触状态栏左角保活重置熄屏计时，不改设置也就无需还原），消失分类按消失时距出发的剩余时间：<0=到点/超时、0-30 分=临近出发、>30 分=提前消失（司机侧无法区分被接走/被取消）。报告 HTML 有「订单动态」章节（有 monitor 数据才显示）。监控模式的 min_match 默认 0（动态统计要看所有单）。
- **通知中心采集（CLI `notify` / `watch` 子命令；采集/监控勾选「同时读取通知」附带；网页端独立入口已移除）**：**默认通道已改为 Mac 侧非截屏直读（2026-12-18）**，三级：① **Mac 横幅 AX 后台监听**（主力，零点击）——推送到达时 Mac 弹的横幅本身就是 NotificationCenter 进程里 AX 可读的窗口，`macnotify.banner_pushes` 1s 轮询窗口文本即捕获（Mac 全屏应用盖不住横幅；Mac 锁屏时横幅不渲染，此通道盲）；② **通知中心面板 AX 直读**（`read_nc_panel`，历史批量）——镜像通知不落 usernoted db2 库（实测第三方只活在面板里），要点时钟开面板（可点区很窄用 **sw-140**）再 AX 抓文本，读完收起，需辅助功能权限；③ **手机截图轮询**（`watch` 子命令，补 Mac 锁屏缺口）——devicectl 纯截图锁屏也能拍、零 HID 输入，OCR 按 `notify.parse_pushes_loose`（锁屏卡没有右上时间标签，按正文特征抽）。`notify --source auto|mac|panel|screen`（默认 auto=库→面板→截屏；库通道只覆盖苹果系落库通知）。harvest/monitor 带 `--capture-pushes`（网页端采集/监控上的「同时读取通知」复选框，默认勾选）时起横幅监听线程（`cli._start_mac_banner_watch`）。字段抽取存 `pushes` 表（指纹去重，三通道同构）。**点开验证**（仅截屏通道）：NC 解析结果里**整卡匹配**（平台一致 + 时刻/起点/价格评分 ≥2 才点）→ 深链进 App → detail=有效 / list 宽松匹配 / **滴滴详情只剩「候补接单」= 已被接走（valid=0）**；每条处理完回主屏。坑：NC 按 App **折叠堆叠**（第一下点击常只是展开分组）；滴滴通知无起点只能靠出发时刻匹配。ipb 的**按键类子命令（home/power/lock/wake）在当前版本全坏**（missing IndigoHIDButton）——home 有底部上滑手势兜底，wake 失败静默；`ipb stream` 在这台 iOS 27 上拿不到 RTP，实时视频流不可用。
- **分析与报告**：`uv run order-watch report` 读库生成自包含 HTML（ECharts 内嵌，离线可看），维度：平台×来源单量、出发小时分布、区县级 OD Top（`report.extract_district` 用已知区县白名单 + OCR 纠错「漂水区→溧水区」+ 停用词兜底；市级兜底正则至少 3 字且后面紧跟「场」的排除——「批发市场」会读出「批发市」）、价格箱线、元/公里散点、发布提前量、座位占比、顺路度分布、数据质量。注意：单量受采集轮数影响，跨平台数量不可直接比；数据是采集时刻的快照，答「什么时间/路线居多」要多时段多天累积。
- **逐单核对页（`audit` 子命令，2026-12-17）**：`uv run order-watch audit` 生成 `data/audit.html`（默认图片走相对路径双击即看；`--inline` 内嵌 base64，供单文件脱离 evidence/ 目录查看）。动机：OCR 缺要素/定位错误这类坏结果只有对着原始证据才能核对——每单展示 列表卡/详情页裁剪截图（`evidence/o{id}_list.jpg`、bbox 存 orders 行，navigator 落库时裁）+ 卡上 OCR 原文（按 bbox 从帧 ocr_json 过滤）+ 解析字段 + 采集时间（first_seen）+ 地理编码决策（`geo_log` 表：选中 POI、全部候选与得分、里程环/超远/缓存命中标记）+ 路线摘要 + **订单编号 #id**（核对页和 /collected 卡片都显示，报告问题报编号即可）；「只看问题单」过滤（缺价格/粗粒度地名/地理编码失败/手动重定位/出发时间异常）。`--backfill` 给旧订单离线补裁剪（用帧存的 OCR 行重解析 + 指纹/时刻起点前缀匹配，不需设备）。网页端工具面板可触发并经 blob 抽屉打开（`GET /api/collected/audit`）。**自动更新（2026-12-18）**：harvest/geocode/monitor 结束时 CLI 自动重生成报告+核对页（`cli._auto_reports`，失败不碍主流程）；页面本身每 20s/30s 轮询文件 Last-Modified 自动重载（cache-busting 参数绕缓存），筛选与滚动位置存 sessionStorage 重载后找回——核对页/报告无需手动重新生成。
- **证据与落库补充（2026-12-17/18）**：`apply_detail` 现在也落 `price_yuan` 和出发时间（此前详情补救拿到的主价被丢弃，造成大量价格未知）；详情页整屏也裁成证据图。订单卡 `list_bbox`/`list_crop` 由 `store.set_evidence` 记录，同单重复出现不重裁。
- **网页端运行入口**：`/collected` 页面的「采集 / 监控 / 工具」面板可从浏览器触发 harvest/monitor/geocode/report/audit/watch（采集/监控带「同时读取通知」复选框；独立「读取手机通知」入口已移除，CLI `notify` 保留；watch=后台监听推送，只读零接触，与采集互斥）——后端 `POST /api/collected/run|stop`、`GET /api/collected/status`（子进程后台跑 order-watch，日志尾轮询；同时只允许一个任务，锁防并发；stop 发 SIGINT 走清理路径），`GET /api/collected/report|audit` 下发报告/核对页 HTML——**必须用 axios blob 下载后页内抽屉展示，不能直接开新标签**（裸导航不带 Authorization，会 401；IAB 还会拦弹窗）。主统计只取采集会话（monitor 会话 params 带 interval，其订单绕过顺路度门槛，只进「订单动态」章节）。geocode 完成后前端自动刷新地图数据。命令行仍然可用，两条入口等价。
- **EnRoute 接入（实验）**：`uv run order-watch geocode --routes 30` 用 EnRoute 的 amap ws_key（只读 backend/data/enroute.db 的 config_kv）做 POI 文本搜索，把订单坐标 + 真实驾车路线（`--routes` 默认全部已定位单，有缓存）写进 `backend/data/collected_orders.json`（gitignore，含家庭住址坐标勿提交；每单带 `captured_at` 采集时间）。后端 `GET /api/collected_orders` 下发；前端新页面 `/collected`（订单地图）画线（虚线=直线示意、实线=真实路线），按平台着色（哈啰蓝/嘀嗒红/滴滴橙/高德绿），可筛选（平台/来源分组/里程区间/上车点距参照点）/点选/时间轴（小时滑块，日期可选）/枢纽屏蔽（火车站/客运站/汽车站/机场 500m 内的单默认隐藏，半径可调；枢纽 POI 由 geocode 按城市采集存 JSON 的 hubs 字段；前端距离用 haversine——别改成度×6371，会差 57 倍，已踩坑）。订单卡显示采集时间与 #编号；重定位对话框（2026-12-18 补上了此前缺失的 UI）城市留空 = 全国搜索（`/api/places/search` 传 `city=全国` 绕过默认城市限定——城市限定会搜出别的城市的同名点，「安徽工业大学」曾在南京被硬凑成「南京理工大学紫金学院」）。筛选变化 → 地图防抖同步重绘（watch filtered）。数值筛选（顺路度/枢纽半径/里程区间/参照点半径）全部用滑块控件。防误匹配（2026-12-17 改为评分制）：城市提示三级（文本里的市 → 区县映射 → `--fallback-city` 兜底）；**提示只到兜底级（弱提示）时把全国候选一并纳入**（同单对侧有区县而本端没有时，对侧城市也作本端兜底提示——仍是弱提示，跨城单不会被锁死），按「关键词↔POI 名公共前缀覆盖率 + 名字互相包含 + 期望区县 +0.5 + 高德排名首位 +0.15」评分选点，得分 <0.35 宁可 miss 也不要硬凑点；超远候选（`--max-dist-km` 默认 800km）直接出局；**订单里程环校验**（有「订单里程」的单，直线距离须在里程的 0.3~1.1 倍内，不符则两侧重搜候选——城市限定+全国合并、先剔除低相似度候选再按里程配对，仍不符丢弃——实测直线/里程比正常单都在 0.75~0.90）；每次选点决策（含候选与得分）写 `geo_log` 供核对页展示；`--refresh` 现在**清全部 POI 缓存**（历史「ok」里的错误不会自愈）；输出按时间窗过滤坏日期。注意：各家列表页长得像，harvest/geocode 开始要认准目标 App；地点命中的剩余问题是截断名与 OCR 误读（日肥市）——用核对页逐单看。
- 运行前提：手机 USB 已连、解锁、「自动锁定=永不」；闲置后首次 devicectl 调用可能超时（driver 已内置预热重试）；Vision 首次调用预热约 30 秒（cli 已内置）。
- 已知坑（都踩过）：Vision 把「订单里程」读成「订単里程」、圆点读成 ・(U+30FB)、●读成「日」、省略号偶尔读成单个「.」（单点不算截断信号，避免误伤正常小数；详情地图标注补全可救）；锚点正则必须支持 20-23 点；奖励/补贴小字行不能当主价（按字号取主价）；车主页 Tab 位置随布局漂移必须 OCR 实时定位；**屏幕底缘残卡（起终点双缺，`is_cut_card`）直接不落库**——此前「三全空才跳」漏进了带价的残卡；只缺一端的仍落库，会话末 `merge_partials` 合并；过期单（昨天的时间）直接跳过不推算明年。
- `data/`（db + frames + evidence/ + report.html + audit.html + watch_screens/ + echarts.min.js）已 gitignore；`data/backup_20261217/` 是 2026-12-17 重置前的全量旧数据（旧 db、frames、旧 collected_orders.json、旧 report/audit——旧核对页连同 evidence 放在同一目录仍可打开）。真实样本截图（含家庭住址）在 `tools/order_capture/data/samples_native/`，同样 gitignore，勿提交。
- 旧工具 `tools/order_capture`（iPhone 镜像 + RapidOCR）已被本工具取代，仅保留作历史参考与截图语料。
