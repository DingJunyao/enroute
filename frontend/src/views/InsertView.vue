<script setup lang="ts">
/** 插入行程：在原计划两点之间插入 1~2 个途经点，评估时间/路程/成本代价。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Position, CirclePlus, Delete } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import PlacePicker, { type PickedPoint } from '../components/PlacePicker.vue'
import RouteAvoidOptions from '../components/RouteAvoidOptions.vue'
import { usePlacesStore } from '../stores/places'
import { useOrdersStore } from '../stores/orders'
import { useConfigStore } from '../stores/config'
import { pollJob, startInsert } from '../api'
import type { AvoidOptions, InsertResult, Policy } from '../types'
import { fmtDistance, fmtMoney, fmtSigned, POLICY_LABELS } from '../utils/format'
import { DEFAULT_AVOID, avoidTag, candidateDetail, candidateTag, durationText, ferryTag, tradeoffTag } from '../utils/routeInfo'
import type { OverlaySpec } from '../map'

const route = useRoute()
const places = usePlacesStore()
const orders = useOrdersStore()
const config = useConfigStore()
/** 成本维度选「全成本」时，成本明细里的「油」实际是每公里总成本口径 */
const costTotalDim = computed(() => config.settings?.cost_dim === 'total')
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const origin = ref<PickedPoint | null>(null)
const dest = ref<PickedPoint | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const policy = ref<Policy>('time')
/** 统一策略 / 分段策略 */
const segmentMode = ref(false)
const segmentPolicies = ref<Policy[]>([])
const avoid = ref<AvoidOptions>({ ...DEFAULT_AVOID })
const waypoints = ref<Array<PickedPoint | null>>([null])
const running = ref(false)
const result = ref<InsertResult | null>(null)

onMounted(async () => {
  await Promise.all([places.fetch(), orders.fetch()])
  // 默认行程：家 → 公司
  const home = places.items.find((p) => p.name.includes('家') && p.lng != null)
  const company = places.items.find((p) => p.name.includes('公司') && p.lng != null)
  if (home) origin.value = { name: home.name, lng: home.lng!, lat: home.lat! }
  if (company) dest.value = { name: company.name, lng: company.lng!, lat: company.lat! }

  // 从「插入等高线」页跳转：用查询参数预填起终点与插入点
  const num = (v: unknown): number | null => {
    const n = typeof v === 'string' ? Number(v) : NaN
    return Number.isFinite(n) ? n : null
  }
  const q = route.query
  const olng = num(q.olng)
  const olat = num(q.olat)
  const dlng = num(q.dlng)
  const dlat = num(q.dlat)
  if (olng != null && olat != null) origin.value = { name: (q.oname as string) || '起点', lng: olng, lat: olat }
  if (dlng != null && dlat != null) dest.value = { name: (q.dname as string) || '终点', lng: dlng, lat: dlat }
  const wlng = num(q.wlng)
  const wlat = num(q.wlat)
  if (wlng != null && wlat != null) waypoints.value = [{ name: '插入点1', lng: wlng, lat: wlat }]

  const fitPts = [origin.value, dest.value, ...waypoints.value].filter(
    (p): p is PickedPoint & { lng: number; lat: number } => p?.lng != null && p?.lat != null,
  )
  if (fitPts.length) {
    setTimeout(() => mapRef.value?.fitPoints(fitPts.map((p) => ({ lng: p.lng, lat: p.lat }))), 300)
  }
})

const canRun = computed(() => {
  if (origin.value?.lng == null || origin.value?.lat == null) return false
  if (dest.value?.lng == null || dest.value?.lat == null) return false
  return waypoints.value.some((w) => w?.lng != null && w?.lat != null)
})

const resultPolicyLabel = computed(() => {
  const key = result.value?.policy || policy.value
  return POLICY_LABELS[key] || key
})

const resultStrategyLabel = computed(() => {
  const ps = result.value?.segment_policies
  if (!ps?.length) return resultPolicyLabel.value
  const unique = Array.from(new Set(ps))
  return unique.length === 1 ? POLICY_LABELS[unique[0]] || unique[0] : '分段策略'
})

const TRAFFIC_COLORS: Record<string, string> = {
  smooth: '#22c55e',
  slow: '#facc15',
  congested: '#f97316',
  severe: '#dc2626',
  unknown: '#94a3b8',
}
const TRAFFIC_LEGEND = [
  { level: 'smooth', label: '畅通', color: TRAFFIC_COLORS.smooth },
  { level: 'slow', label: '缓行', color: TRAFFIC_COLORS.slow },
  { level: 'congested', label: '拥堵', color: TRAFFIC_COLORS.congested },
  { level: 'severe', label: '严重拥堵', color: TRAFFIC_COLORS.severe },
]

const resultTrafficSourceLabel = computed(() => {
  const src = result.value?.inserted?.traffic_source
  if (src === 'realtime') return '实时路况'
  if (src === 'mixed') return '实时 + 时段预估'
  return '按出发时间预估'
})

const activeWaypoints = computed(() =>
  waypoints.value.filter((w): w is PickedPoint => w?.lng != null && w?.lat != null),
)
const activeWaypointIndexes = computed(() =>
  waypoints.value
    .map((w, i) => (w?.lng != null && w?.lat != null ? i : -1))
    .filter((i) => i >= 0),
)
const legCount = computed(() => activeWaypoints.value.length + 1)
const legLabels = computed(() => {
  const names = [
    origin.value?.name || '起点',
    ...activeWaypoints.value.map((w, i) => w.name || `插入点${i + 1}`),
    dest.value?.name || '终点',
  ]
  return Array.from({ length: legCount.value }, (_, i) => ({
    from: names[i] || '起点',
    to: names[i + 1] || '终点',
  }))
})

// 进入分段模式或路段数变化时，补齐/裁剪每段策略（新增路段沿用当前通用策略）
watch(
  [legCount, segmentMode],
  ([n, enabled]) => {
    if (!enabled) return
    const next = segmentPolicies.value.slice(0, n)
    while (next.length < n) next.push(policy.value)
    segmentPolicies.value = next
  },
  { immediate: true },
)

// 起终点/插入点实时上图（选完即可见，无需先跑分析）
const pointMarkers = computed<OverlaySpec[]>(() => {
  const specs: OverlaySpec[] = []
  if (origin.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'points', id: 'o', pos: { lng: origin.value.lng, lat: origin.value.lat! }, opts: { label: origin.value.name || '起点', color: '#f56c6c' } })
  }
  if (dest.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'points', id: 'd', pos: { lng: dest.value.lng, lat: dest.value.lat! }, opts: { label: dest.value.name || '终点', color: '#f56c6c' } })
  }
  waypoints.value.forEach((w, i) => {
    if (w?.lng != null && w?.lat != null) {
      specs.push({ kind: 'marker', group: 'points', id: `w${i}`, pos: { lng: w.lng, lat: w.lat }, opts: { label: w.name || `插入点${i + 1}`, color: '#e6a23c' } })
    }
  })
  return specs
})
watch(pointMarkers, (specs) => mapRef.value?.setOverlays('points', specs), { deep: true })

// 任一输入变化后，旧分析结果与路线立即失效
function clearResult() {
  if (!result.value) return
  result.value = null
  mapRef.value?.setOverlays('insert', [])
}
watch(
  [origin, dest, departMode, departAt, policy, segmentMode, segmentPolicies, avoid, waypoints],
  clearResult,
  { deep: true },
)

function canMoveWaypoint(i: number, delta: number) {
  const pos = activeWaypointIndexes.value.indexOf(i)
  const target = pos + delta
  return pos >= 0 && target >= 0 && target < activeWaypointIndexes.value.length
}

/** 仅在实际生效（有坐标）的插入点之间交换顺序，空槽位保持原位 */
function moveWaypoint(i: number, delta: number) {
  if (!canMoveWaypoint(i, delta)) return
  const pos = activeWaypointIndexes.value.indexOf(i)
  const j = activeWaypointIndexes.value[pos + delta]
  const arr = waypoints.value.slice()
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
  waypoints.value = arr
}

function addSlot() {
  if (waypoints.value.length < 2) waypoints.value.push(null)
}

function removeSlot(i: number) {
  waypoints.value.splice(i, 1)
  if (waypoints.value.length === 0) waypoints.value.push(null)
}

function importFromOrder(idx: number, slot: number) {
  const o = orders.items[idx]
  if (!o || o.pickup_lng == null) {
    ElMessage.warning('该订单没有上车点坐标')
    return
  }
  waypoints.value[slot] = { name: `${o.name}·上车点`, lng: o.pickup_lng, lat: o.pickup_lat! }
}

const orderOptions = computed(() =>
  orders.items.map((o, i) => ({ i, label: `${o.name}（上车：${o.pickup_name || '未设'}）` })),
)

async function run() {
  const wps = waypoints.value.filter(
    (w): w is PickedPoint & { lng: number; lat: number } => w?.lng != null && w?.lat != null,
  )
  if (
    origin.value?.lng == null || origin.value?.lat == null
    || dest.value?.lng == null || dest.value?.lat == null
    || wps.length === 0
  ) {
    ElMessage.warning('请设置起终点与至少一个插入点')
    return
  }
  running.value = true
  try {
    // 分段模式：按实际路段数带上每段策略；统一模式不传，后端全部使用 policy
    const perSegmentPolicies = segmentMode.value
      ? Array.from({ length: legCount.value }, (_, i) => segmentPolicies.value[i] || policy.value)
      : undefined
    const { job_id } = await startInsert({
      origin: { name: origin.value.name, lng: origin.value.lng!, lat: origin.value.lat! },
      dest: { name: dest.value.name, lng: dest.value.lng!, lat: dest.value.lat! },
      depart_at: departMode.value === 'custom' && departAt.value ? departAt.value : null,
      waypoints: wps,
      policy: policy.value,
      segment_policies: perSegmentPolicies,
      avoid: { ...avoid.value },
    })
    result.value = await pollJob<InsertResult>(job_id)
    drawResult()
    ElMessage.success('分析完成')
  } catch (err: any) {
    ElMessage.error(err.message || '分析失败')
  } finally {
    running.value = false
  }
}

function drawResult() {
  if (!result.value || !origin.value?.lng) return
  const specs: OverlaySpec[] = []
  const inserted = result.value.inserted
  const traffic = inserted.traffic ?? []

  if (inserted.path.length > 1) {
    const points = inserted.path.map(([lng, lat]) => ({ lng, lat }))
    // 白色描边 + 底色，作为路况色段之间的兜底（未知路段/无路况数据时可见）
    specs.push({
      kind: 'polyline', group: 'insert', id: 'inserted-casing', points,
      opts: { color: '#ffffff', weight: 7, opacity: 0.85 },
    })
    specs.push({
      kind: 'polyline', group: 'insert', id: 'inserted', points,
      opts: { color: '#409eff', weight: 5, opacity: traffic.length ? 0.45 : 0.95 },
    })
  }

  // 导航式路况着色
  traffic.forEach((seg, i) => {
    if (seg.path.length > 1) {
      specs.push({
        kind: 'polyline', group: 'insert', id: `traffic-${i}`,
        points: seg.path.map(([lng, lat]) => ({ lng, lat })),
        opts: { color: TRAFFIC_COLORS[seg.level] || TRAFFIC_COLORS.unknown, weight: 5, opacity: 0.95 },
      })
    }
  })

  // 原行程：同样按路况着色，但用淡色虚线放在最上层，和插入后实线区分
  const baseline = result.value.baseline
  const baselineTraffic = baseline.traffic ?? []
  if (baseline.path.length > 1) {
    const points = baseline.path.map(([lng, lat]) => ({ lng, lat }))
    specs.push({
      kind: 'polyline', group: 'insert', id: 'baseline-base', points,
      opts: { color: '#9ca3af', weight: 3, dashArray: '10,8', opacity: 0.3 },
    })
    baselineTraffic.forEach((seg, i) => {
      if (seg.path.length > 1) {
        specs.push({
          kind: 'polyline', group: 'insert', id: `baseline-traffic-${i}`,
          points: seg.path.map(([lng, lat]) => ({ lng, lat })),
          opts: {
            color: TRAFFIC_COLORS[seg.level] || TRAFFIC_COLORS.unknown,
            weight: 3, dashArray: '10,8', opacity: 0.65,
          },
        })
      }
    })
  }

  // 点位由 pointMarkers 常驻渲染，这里只画路线
  mapRef.value?.setOverlays('insert', specs)
  const pts: any[] = [origin.value, dest.value, ...result.value.waypoints]
  setTimeout(() => mapRef.value?.fitPoints(pts.filter((p) => p?.lng != null)), 100)
}

function deltaClass(v: number, higherIsWorse = true) {
  if (v === 0) return ''
  if (higherIsWorse) return v > 0 ? 'neg' : 'pos'
  return v > 0 ? 'pos' : 'neg'
}

function wpName(i: number) {
  return result.value?.waypoints[i]?.name || `插入点${i + 1}`
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <h3 class="card-title">原计划行程</h3>
        <PlacePicker v-model="origin" label="起点" placeholder="起点（默认家）" />
        <PlacePicker v-model="dest" label="终点" placeholder="终点（默认公司）" />
        <div class="field-row">
          <span class="field-label">出发时间</span>
          <el-radio-group v-model="departMode" size="small">
            <el-radio-button value="now">现在</el-radio-button>
            <el-radio-button value="custom">指定</el-radio-button>
          </el-radio-group>
          <el-date-picker
            v-if="departMode === 'custom'"
            v-model="departAt"
            type="datetime"
            size="small"
            value-format="YYYY-MM-DDTHH:mm:ss"
            style="flex: 1"
          />
        </div>
        <div class="field-row">
          <span class="field-label">{{ segmentMode ? '直达策略' : '优先策略' }}</span>
          <el-radio-group v-model="policy" size="small">
            <el-radio-button v-for="(label, key) in POLICY_LABELS" :key="key" :value="key">{{ label }}</el-radio-button>
          </el-radio-group>
        </div>
        <div class="field-row">
          <span class="field-label">分段设置</span>
          <el-switch v-model="segmentMode" size="small" />
          <span class="muted">{{ segmentMode ? '直达用上方策略，各路段在下方单独设置' : '全部路段使用同一策略' }}</span>
        </div>
        <RouteAvoidOptions v-model="avoid" />
      </div>

      <div class="card">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px">
          <h3 class="card-title" style="margin: 0">插入点（1~2 个）</h3>
          <el-button size="small" :icon="CirclePlus" :disabled="waypoints.length >= 2" @click="addSlot">加一个</el-button>
        </div>
        <div v-for="(w, i) in waypoints" :key="i" class="wp-slot">
          <PlacePicker v-model="waypoints[i]" :label="`插入点${i + 1}`" placeholder="选择或点选插入点" allow-reselect />
          <div v-if="w && activeWaypointIndexes.length >= 2" class="wp-order-row">
            <span class="muted">顺序</span>
            <el-button size="small" text :disabled="!canMoveWaypoint(i, -1)" @click="moveWaypoint(i, -1)">上移</el-button>
            <el-button size="small" text :disabled="!canMoveWaypoint(i, 1)" @click="moveWaypoint(i, 1)">下移</el-button>
          </div>
          <div class="field-row" v-if="!w">
            <span class="field-label">从订单</span>
            <el-select size="small" placeholder="导入订单上车点" style="flex: 1" @change="(idx: number) => importFromOrder(idx, i)">
              <el-option v-for="o in orderOptions" :key="o.i" :value="o.i" :label="o.label" />
            </el-select>
            <el-button size="small" text type="danger" :icon="Delete" @click="removeSlot(i)" />
          </div>
        </div>
        <div v-if="segmentMode && legCount >= 2" class="seg-policy-block">
          <div class="seg-policy-title">各路段策略</div>
          <div v-for="(leg, i) in legLabels" :key="`${i}-${leg.from}-${leg.to}`" class="seg-policy-row">
            <span class="seg-policy-name">{{ leg.from }} → {{ leg.to }}</span>
            <el-select v-model="segmentPolicies[i]" size="small" placeholder="选择策略" style="width: 116px">
              <el-option v-for="(label, key) in POLICY_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
          </div>
        </div>
        <el-button type="primary" style="width: 100%" :icon="Position" :loading="running" :disabled="!canRun" @click="run">
          分析插入代价
        </el-button>
      </div>

      <div v-if="result" class="card">
        <h3 class="card-title">代价对比</h3>
        <div class="strategy-summary">直达：{{ resultPolicyLabel }} · 插入后：{{ resultStrategyLabel }}</div>
        <div class="compare-grid">
          <div class="cmp-col head">
            <div class="cmp-cell"></div>
            <div class="cmp-cell">直达</div>
            <div class="cmp-cell">插入后</div>
            <div class="cmp-cell">变化</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">路程</div>
            <div class="cmp-cell">{{ fmtDistance(result.baseline.distance_m) }}</div>
            <div class="cmp-cell">{{ fmtDistance(result.inserted.distance_m) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.distance_m)">{{ fmtSigned(result.deltas.distance_m / 1000, 1) }} km</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">耗时</div>
            <div class="cmp-cell">{{ durationText(result.baseline) }}</div>
            <div class="cmp-cell">{{ durationText(result.inserted) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.duration_s)">{{ fmtSigned(result.deltas.duration_s / 60, 0) }} 分</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">成本</div>
            <div class="cmp-cell">{{ fmtMoney(result.baseline.cost_yuan) }}</div>
            <div class="cmp-cell">{{ fmtMoney(result.inserted.cost_yuan) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.cost_yuan)">
              {{ fmtSigned(result.deltas.cost_yuan) }}
              <div class="muted">{{ costTotalDim ? '成本' : '油' }}{{ fmtSigned(result.deltas.fuel_yuan) }} + 路费{{ fmtSigned(result.deltas.toll_yuan) }}</div>
            </div>
          </div>
        </div>
        <div class="segments">
          <div class="seg-title">原行程（直达）</div>
          <div class="seg-line">
            <b>{{ origin?.name || '起点' }} → {{ dest?.name || '终点' }}</b>
            <span v-if="result.policy" class="seg-policy-tag">{{ POLICY_LABELS[result.policy] || result.policy }}</span>
            <span v-if="result.baseline.traffic_source" class="seg-policy-tag">
              {{ result.baseline.traffic_source === 'realtime' ? '实时路况' : '预估路况' }}
            </span>
            <span v-if="ferryTag(result.baseline)" class="seg-policy-tag warn">{{ ferryTag(result.baseline) }}</span>
            <span v-if="avoidTag(result.baseline)" class="seg-policy-tag" :title="candidateDetail(result.baseline)">{{ avoidTag(result.baseline) }}</span>
            <span v-if="tradeoffTag(result.baseline)" class="seg-policy-tag">{{ tradeoffTag(result.baseline) }}</span>
            <span v-if="candidateTag(result.baseline)" class="seg-policy-tag" :title="candidateDetail(result.baseline)">{{ candidateTag(result.baseline) }}</span>
            ：{{ fmtDistance(result.baseline.distance_m) }} / {{ durationText(result.baseline) }} / {{ fmtMoney(result.baseline.cost_yuan) }}
          </div>
          <div class="seg-title" style="margin-top: 8px">插入后行程（{{ resultStrategyLabel }} · {{ result.provider === 'mock' ? '演示数据' : `数据源 ${result.provider}` }}）</div>
          <div v-if="ferryTag(result.inserted) || avoidTag(result.inserted)" class="muted">
            {{ ferryTag(result.inserted) }}
            <template v-if="ferryTag(result.inserted) && avoidTag(result.inserted)"> · </template>
            {{ avoidTag(result.inserted) }}
          </div>
          <div class="traffic-legend">
            <span class="traffic-legend-label">路况：{{ resultTrafficSourceLabel }}</span>
            <span v-for="item in TRAFFIC_LEGEND" :key="item.level" class="traffic-item">
              <i :style="{ background: item.color }"></i>{{ item.label }}
            </span>
          </div>
          <div v-for="(seg, i) in result.segments" :key="i" class="seg-line">
            <b>{{ i === 0 ? '起点' : wpName(i - 1) }} → {{ i === result.segments.length - 1 ? '终点' : wpName(i) }}</b>
            <span v-if="seg.policy" class="seg-policy-tag">{{ POLICY_LABELS[seg.policy] }}</span>
            <span v-if="seg.traffic_source && seg.traffic?.length" class="seg-policy-tag">
              {{ seg.traffic_source === 'realtime' ? '实时路况' : '预估路况' }}
            </span>
            <span v-if="ferryTag(seg)" class="seg-policy-tag warn">{{ ferryTag(seg) }}</span>
            <span v-if="avoidTag(seg)" class="seg-policy-tag" :title="candidateDetail(seg)">{{ avoidTag(seg) }}</span>
            <span v-if="tradeoffTag(seg)" class="seg-policy-tag">{{ tradeoffTag(seg) }}</span>
            <span v-if="candidateTag(seg)" class="seg-policy-tag" :title="candidateDetail(seg)">{{ candidateTag(seg) }}</span>
            ：{{ fmtDistance(seg.distance_m) }} / {{ durationText(seg) }} / {{ fmtMoney(seg.cost_yuan) }}
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div v-if="!result" class="map-tip">设置原行程与插入点后分析；虚线为原行程，实线为插入后，颜色表示路况</div>
      <div v-else class="map-tip">
        <div>
          <b>插入变化</b>：{{ fmtSigned(result.deltas.distance_m / 1000, 1) }} km ·
          {{ fmtSigned(result.deltas.duration_s / 60, 0) }} 分 ·
          {{ fmtSigned(result.deltas.cost_yuan) }} 元
        </div>
        <div class="traffic-legend map-legend">
          <span v-for="item in TRAFFIC_LEGEND" :key="item.level" class="traffic-item">
            <i :style="{ background: item.color }"></i>{{ item.label }}
          </span>
        </div>
        <div class="muted">
          {{ resultTrafficSourceLabel }} · 虚线：原行程 · 实线：插入后
          <template v-if="ferryTag(result.inserted)"> · {{ ferryTag(result.inserted) }}</template>
        </div>
      </div>
    </MapContainer>
  </div>
</template>

<style scoped>
.wp-slot { border-bottom: 1px dashed var(--el-border-color-lighter); padding-bottom: 6px; margin-bottom: 6px; }
.wp-order-row { display: flex; align-items: center; gap: 2px; padding-left: 96px; margin: -6px 0 4px; }
.wp-order-row .el-button + .el-button { margin-left: 0; }
.seg-policy-block { margin: 10px 0; padding-top: 8px; border-top: 1px dashed var(--el-border-color-lighter); }
.seg-policy-title { font-size: 12px; font-weight: 600; margin-bottom: 6px; }
.seg-policy-row { display: flex; align-items: center; gap: 8px; margin: 6px 0; }
.seg-policy-name { flex: 1; min-width: 0; font-size: 12px; color: var(--el-text-color-regular); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.compare-grid { display: flex; flex-direction: column; gap: 2px; }
.cmp-col { display: flex; gap: 2px; }
.cmp-col.head .cmp-cell { font-weight: 600; color: var(--el-text-color-secondary); }
.cmp-cell { flex: 1; background: var(--el-fill-color-light); padding: 6px 8px; border-radius: 4px; font-size: 12px; }
.cmp-col.head .cmp-cell { background: transparent; }
.pos { color: var(--el-color-success); }
.neg { color: var(--el-color-danger); }
.muted { color: var(--el-text-color-secondary); font-size: 11px; }
.strategy-summary { font-size: 12px; color: var(--el-text-color-secondary); margin: -2px 0 8px; }
.traffic-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 4px 0 6px; font-size: 11px; color: var(--el-text-color-secondary); }
.traffic-legend-label { font-weight: 600; }
.traffic-item { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; }
.traffic-item i { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.map-legend { margin: 4px 0 2px; }
.segments { margin-top: 10px; font-size: 12px; }
.seg-title { font-weight: 600; margin-bottom: 4px; }
.seg-line { margin: 3px 0; color: var(--el-text-color-regular); }
.seg-policy-tag { margin-left: 6px; padding: 0 5px; border-radius: 3px; background: var(--el-fill-color); color: var(--el-text-color-secondary); font-size: 11px; }
.seg-policy-tag.warn { background: #fdf6ec; color: #b88230; }
</style>
