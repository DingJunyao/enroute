<script setup lang="ts">
/** 订单对比选优：原计划行程 + 候选订单 → 绕行/成本/收益/截止时间 全维度对比。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Edit, Delete, Position, Switch } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import PlacePicker, { type PickedPoint } from '../components/PlacePicker.vue'
import RouteAvoidOptions from '../components/RouteAvoidOptions.vue'
import { useOrdersStore } from '../stores/orders'
import { useConfigStore } from '../stores/config'
import { usePlacesStore } from '../stores/places'
import { pollJob, startCompare } from '../api'
import type { AvoidOptions, CompareResult, CompareRow, Policy } from '../types'
import {
  MODE_LABELS,
  POLICY_LABELS,
  TOLL_OPTION_LABELS,
  fmtDistance,
  fmtDuration,
  fmtMoney,
  fmtSigned,
  fmtTimeHHMM,
} from '../utils/format'
import { DEFAULT_AVOID, avoidTag, candidateDetail, candidateTag, durationText, ferryTag, tradeoffTag } from '../utils/routeInfo'
import type { OverlaySpec } from '../map'

const orders = useOrdersStore()
const config = useConfigStore()
const places = usePlacesStore()
/** 成本维度选「全成本」时，成本明细里的「油费」实际是每公里总成本口径 */
const costTotalDim = computed(() => config.settings?.cost_dim === 'total')
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const origin = ref<PickedPoint | null>(null)
const dest = ref<PickedPoint | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const priority = ref<'net' | 'extra_time' | 'extra_distance'>('net')
const provider = ref<string>('auto')
const selected = ref<Set<number>>(new Set())

// 自己行程分段策略：原计划直达 / 去接乘客 / 送完乘客回原终点
const baselinePolicy = ref<Policy>('cost')
const pickupPolicy = ref<Policy>('cost')
const finalPolicy = ref<Policy>('cost')
const avoid = ref<AvoidOptions>({ ...DEFAULT_AVOID })

// 载客段策略覆盖（按订单）：auto 按高速费承担方式决定，手动可覆盖；本地记忆
type OrderPolicyChoice = 'auto' | Policy
const ORDER_POLICY_KEY = 'enroute.compare.orderPolicies'
const orderPolicies = reactive<Record<number, OrderPolicyChoice>>({})
try {
  const saved = JSON.parse(localStorage.getItem(ORDER_POLICY_KEY) || '{}')
  for (const [key, value] of Object.entries(saved || {})) {
    if (['auto', 'time', 'distance', 'cost'].includes(String(value))) {
      orderPolicies[Number(key)] = value as OrderPolicyChoice
    }
  }
} catch {
  // 本地存储不可用或格式损坏时忽略
}
watch(
  orderPolicies,
  (value) => {
    try {
      localStorage.setItem(ORDER_POLICY_KEY, JSON.stringify(value))
    } catch {
      // 忽略写入失败
    }
  },
  { deep: true },
)

function defaultPolicyForToll(tollOption: string | undefined): Policy {
  return tollOption === 'passenger_pays' ? 'time' : 'cost'
}
function orderPolicyChoice(o: { id: number }): OrderPolicyChoice {
  return orderPolicies[o.id] || 'auto'
}
function setOrderPolicy(id: number, value: OrderPolicyChoice) {
  orderPolicies[id] = value
}
function resolvedOrderPolicy(o: { id: number; toll_option: string }): Policy {
  const choice = orderPolicyChoice(o)
  return choice === 'auto' ? defaultPolicyForToll(o.toll_option) : choice
}
function orderPolicyHint(o: { id: number; toll_option: string }): string {
  return orderPolicyChoice(o) === 'auto'
    ? `自动·${POLICY_LABELS[resolvedOrderPolicy(o)]}`
    : '手动指定'
}
function orderPoliciesPayload(): Record<string, OrderPolicyChoice> {
  const out: Record<string, OrderPolicyChoice> = {}
  for (const o of orders.items) out[String(o.id)] = orderPolicyChoice(o)
  return out
}

// 任一策略/行程/候选单变化后，旧结果立即失效，避免看到与当前设置不符的对比
function clearResult() {
  if (!result.value) return
  result.value = null
  activeRow.value = null
  mapRef.value?.clearGroup('compare')
}

// 记住上次的行程方向与策略，刷新/HMR 后不再悄悄回到「家 → 公司」
const TRIP_KEY = 'enroute.compare.trip'
function saveTrip() {
  try {
    localStorage.setItem(TRIP_KEY, JSON.stringify({
      origin: origin.value,
      dest: dest.value,
      baselinePolicy: baselinePolicy.value,
      pickupPolicy: pickupPolicy.value,
      finalPolicy: finalPolicy.value,
      priority: priority.value,
      provider: provider.value,
      departMode: departMode.value,
      departAt: departAt.value,
      avoid: { ...avoid.value },
    }))
  } catch {
    // 忽略写入失败
  }
}

function restoreTrip() {
  let saved: any
  try {
    const raw = localStorage.getItem(TRIP_KEY)
    if (!raw) return
    saved = JSON.parse(raw)
  } catch {
    return
  }
  const validPoint = (p: any) => p && typeof p.lng === 'number' && typeof p.lat === 'number'
  if (validPoint(saved.origin)) {
    origin.value = { name: String(saved.origin.name || ''), lng: saved.origin.lng, lat: saved.origin.lat }
  }
  if (validPoint(saved.dest)) {
    dest.value = { name: String(saved.dest.name || ''), lng: saved.dest.lng, lat: saved.dest.lat }
  }
  const policies: Policy[] = ['time', 'distance', 'cost']
  if (policies.includes(saved.baselinePolicy)) baselinePolicy.value = saved.baselinePolicy
  if (policies.includes(saved.pickupPolicy)) pickupPolicy.value = saved.pickupPolicy
  if (policies.includes(saved.finalPolicy)) finalPolicy.value = saved.finalPolicy
  if (['net', 'extra_time', 'extra_distance'].includes(saved.priority)) priority.value = saved.priority
  if (typeof saved.provider === 'string') provider.value = saved.provider
  if (saved.departMode === 'custom' || saved.departMode === 'now') departMode.value = saved.departMode
  if (typeof saved.departAt === 'string') departAt.value = saved.departAt
  if (saved.avoid && typeof saved.avoid === 'object') {
    avoid.value = {
      tolls: !!saved.avoid.tolls,
      ferry: !!saved.avoid.ferry,
      highway: !!saved.avoid.highway,
    }
  }
}

watch(
  [origin, dest, departMode, departAt, baselinePolicy, pickupPolicy, finalPolicy, priority, provider, avoid],
  () => {
    clearResult()
    saveTrip()
  },
  { deep: true },
)
watch(orderPolicies, clearResult, { deep: true })

function toggleOrder(id: number, checked: boolean) {
  if (checked) selected.value.add(id)
  else selected.value.delete(id)
  clearResult()
}

const running = ref(false)
const progress = ref(0)
const result = ref<CompareResult | null>(null)
const activeRow = ref<CompareRow | null>(null)

const dialog = reactive({
  visible: false,
  saving: false,
  id: null as number | null,
  name: '',
  pickup: null as PickedPoint | null,
  dropoff: null as PickedPoint | null,
  mode: 'exclusive' as 'exclusive' | 'shared',
  revenue: 30,
  toll_option: 'driver_all' as 'driver_all' | 'share_50' | 'passenger_pays',
  deadline: '' as string,
  notes: '',
})

onMounted(async () => {
  await Promise.all([orders.fetch(), config.fetch(), places.fetch()])
  restoreTrip()
  selected.value = new Set(orders.items.map((o) => o.id))
  // 默认行程：家 → 公司（若上次已保存过行程，则沿用上次方向）
  if (!origin.value && !dest.value) {
    const home = places.items.find((p) => p.name.includes("家") && p.lng != null)
    const company = places.items.find((p) => p.name.includes("公司") && p.lng != null)
    if (home) origin.value = { name: home.name, lng: home.lng!, lat: home.lat! }
    if (company) dest.value = { name: company.name, lng: company.lng!, lat: company.lat! }
  }
  if (origin.value && dest.value) {
    setTimeout(() => mapRef.value?.fitPoints([{ lng: origin.value!.lng!, lat: origin.value!.lat! }, { lng: dest.value!.lng!, lat: dest.value!.lat! }]), 300)
    drawOrderPoints()
  }
})

const selectedOrders = computed(() => orders.items.filter((o) => selected.value.has(o.id)))

function swapTrip() {
  const from = origin.value
  origin.value = dest.value ? { ...dest.value } : null
  dest.value = from ? { ...from } : null
  if (origin.value?.lng != null && dest.value?.lng != null) {
    setTimeout(
      () => mapRef.value?.fitPoints([
        { lng: origin.value!.lng!, lat: origin.value!.lat! },
        { lng: dest.value!.lng!, lat: dest.value!.lat! },
      ]),
      100,
    )
  }
}

// 起终点实时上图（选完即可见，无需先跑对比）
const tripMarkers = computed<OverlaySpec[]>(() => {
  const specs: OverlaySpec[] = []
  if (origin.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'trip', id: 'o', pos: { lng: origin.value.lng, lat: origin.value.lat! }, opts: { label: origin.value.name || '起点', color: '#f56c6c' } })
  }
  if (dest.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'trip', id: 'd', pos: { lng: dest.value.lng, lat: dest.value.lat! }, opts: { label: dest.value.name || '终点', color: '#f56c6c' } })
  }
  return specs
})
watch(tripMarkers, (specs) => mapRef.value?.setOverlays('trip', specs), { deep: true })

// 订单对话框里待保存的上/下车点实时上图
const draftMarkers = computed<OverlaySpec[]>(() => {
  if (!dialog.visible) return []
  const specs: OverlaySpec[] = []
  if (dialog.pickup?.lng != null) {
    specs.push({ kind: 'marker', group: 'draft', id: 'pk', pos: { lng: dialog.pickup.lng, lat: dialog.pickup.lat! }, opts: { label: '上车点', color: '#67c23a' } })
  }
  if (dialog.dropoff?.lng != null) {
    specs.push({ kind: 'marker', group: 'draft', id: 'dp', pos: { lng: dialog.dropoff.lng, lat: dialog.dropoff.lat! }, opts: { label: '下车点', color: '#e6a23c' } })
  }
  return specs
})
watch(draftMarkers, (specs) => mapRef.value?.setOverlays('draft', specs), { deep: true })

function openCreate() {
  Object.assign(dialog, {
    visible: true, id: null, name: '', pickup: null, dropoff: null,
    mode: 'exclusive', revenue: 30, toll_option: 'driver_all', deadline: '', notes: '',
  })
}

function openEdit(o: any) {
  Object.assign(dialog, {
    visible: true,
    id: o.id,
    name: o.name,
    pickup: o.pickup_lng != null ? { name: o.pickup_name, lng: o.pickup_lng, lat: o.pickup_lat } : null,
    dropoff: o.dropoff_lng != null ? { name: o.dropoff_name, lng: o.dropoff_lng, lat: o.dropoff_lat } : null,
    mode: o.mode,
    revenue: o.revenue,
    toll_option: o.toll_option,
    deadline: o.deadline || '',
    notes: o.notes || '',
  })
}

async function saveOrder() {
  if (!dialog.name.trim()) {
    ElMessage.warning('请填写订单名/乘客标识')
    return
  }
  dialog.saving = true
  try {
    const data = {
      name: dialog.name.trim(),
      pickup_name: dialog.pickup?.name || '',
      pickup_lng: dialog.pickup?.lng ?? null,
      pickup_lat: dialog.pickup?.lat ?? null,
      dropoff_name: dialog.dropoff?.name || '',
      dropoff_lng: dialog.dropoff?.lng ?? null,
      dropoff_lat: dialog.dropoff?.lat ?? null,
      mode: dialog.mode,
      revenue: dialog.revenue,
      toll_option: dialog.toll_option,
      deadline: dialog.deadline || null,
      notes: dialog.notes,
    }
    if (dialog.id) await orders.update(dialog.id, data)
    else await orders.create(data)
    selected.value = new Set(orders.items.map((o) => o.id))
    dialog.visible = false
    drawOrderPoints()
    clearResult()
  } catch (err: any) {
    ElMessage.error(err.message)
  } finally {
    dialog.saving = false
  }
}

async function removeOrder(o: any) {
  await ElMessageBox.confirm(`删除订单「${o.name}」？`, '确认', { type: 'warning' })
  await orders.remove(o.id)
  selected.value.delete(o.id)
  delete orderPolicies[o.id]
  drawOrderPoints()
  clearResult()
}

function drawOrderPoints() {
  const specs: OverlaySpec[] = []
  orders.items.forEach((o, i) => {
    if (o.pickup_lng != null) {
      specs.push({ kind: 'marker', group: 'orders', id: `pk-${o.id}`, pos: { lng: o.pickup_lng, lat: o.pickup_lat! }, opts: { label: `上${i + 1}`, color: '#67c23a' } })
    }
    if (o.dropoff_lng != null) {
      specs.push({ kind: 'marker', group: 'orders', id: `dp-${o.id}`, pos: { lng: o.dropoff_lng, lat: o.dropoff_lat! }, opts: { label: `下${i + 1}`, color: '#e6a23c' } })
    }
  })
  mapRef.value?.setOverlays('orders', specs)
}

async function runCompare() {
  if (!origin.value?.lng || !dest.value?.lng) {
    ElMessage.warning('请先设置原计划行程起终点')
    return
  }
  if (selectedOrders.value.length === 0) {
    ElMessage.warning('请至少选择一个订单参与对比')
    return
  }
  running.value = true
  progress.value = 0
  activeRow.value = null
  try {
    const { job_id } = await startCompare({
      origin: { name: origin.value.name, lng: origin.value.lng!, lat: origin.value.lat! },
      dest: { name: dest.value.name, lng: dest.value.lng!, lat: dest.value.lat! },
      depart_at: departMode.value === 'custom' && departAt.value ? departAt.value : null,
      order_ids: selectedOrders.value.map((o) => o.id),
      priority: priority.value,
      baseline_policy: baselinePolicy.value,
      pickup_leg_policy: pickupPolicy.value,
      final_leg_policy: finalPolicy.value,
      order_policies: orderPoliciesPayload(),
      avoid: { ...avoid.value },
      provider: provider.value === 'auto' ? undefined : provider.value,
    })
    result.value = await pollJob<CompareResult>(job_id, (p) => (progress.value = p))
    drawOrderPoints()
    // 默认展示最优单的完整路线（含送完乘客回原终点）；全部来不及时展示第一单，便于查看原因
    const top =
      result.value.results.find((r) => r.id === result.value!.best_id && !r.error)
      || result.value.results.find((r) => !r.error)
    if (top) showRow(top)
    else mapRef.value?.clearGroup('compare')
    ElMessage.success('对比完成')
  } catch (err: any) {
    ElMessage.error(err.message || '对比失败')
  } finally {
    running.value = false
  }
}

function showRow(row: CompareRow) {
  activeRow.value = row
  if (!result.value) return
  const specs: OverlaySpec[] = []
  // 基线灰线
  if (result.value.baseline.path.length > 1) {
    specs.push({
      kind: 'polyline', group: 'compare', id: 'baseline',
      points: result.value.baseline.path.map(([lng, lat]) => ({ lng, lat })),
      opts: { color: '#909399', weight: 3, dashArray: '8,6', opacity: 0.8 },
    })
  }
  // 选中订单三段腿（去接 → 载客 → 送完回原终点）
  row.legs?.forEach((leg, i) => {
    if (leg.path.length > 1) {
      specs.push({
        kind: 'polyline', group: 'compare', id: `leg-${i}`,
        points: leg.path.map(([lng, lat]) => ({ lng, lat })),
        opts: { color: LEG_COLORS[i] || '#409eff', weight: 5, opacity: 0.95 },
      })
    }
  })
  if (row.pickup?.lng) specs.push({ kind: 'marker', group: 'compare', id: 'p', pos: { lng: row.pickup.lng, lat: row.pickup.lat }, opts: { label: '上车', color: '#67c23a' } })
  if (row.dropoff?.lng) specs.push({ kind: 'marker', group: 'compare', id: 'q', pos: { lng: row.dropoff.lng, lat: row.dropoff.lat }, opts: { label: '下车', color: '#e6a23c' } })
  mapRef.value?.setOverlays('compare', specs)
  const pts: any[] = [origin.value, dest.value]
  if (row.pickup?.lng) pts.push(row.pickup)
  if (row.dropoff?.lng) pts.push(row.dropoff)
  setTimeout(() => mapRef.value?.fitPoints(pts.filter((p) => p?.lng != null)), 100)
}

const LEG_COLORS = ['#409eff', '#67c23a', '#e6a23c']

function policyLabel(value: string | null | undefined) {
  if (!value) return '—'
  return POLICY_LABELS[value] || value
}

function rowTotalCost(row: CompareRow) {
  if (row.total_cost_yuan != null) return row.total_cost_yuan
  return (row.legs || []).reduce((sum, leg) => sum + (leg.cost_yuan || 0), 0)
}

function rowDurationText(row: CompareRow) {
  const expected = row.total_duration_s || 0
  const max = row.total_duration_max_s || 0
  if (max > expected + 30) return `${fmtDuration(expected)}（最坏 ${fmtDuration(max)}）`
  return fmtDuration(expected)
}

function etaDeltaText(row: CompareRow) {
  const s = row.arrival_delta_s
  if (s == null || s <= 0) return ''
  // 截止只到分钟，同分钟内到达视为准点
  if (s < 60) return '准点'
  return `晚 ${Math.ceil(s / 60)} 分钟`
}

function deadlineRiskText(row: CompareRow) {
  if (!row.deadline_risk) return ''
  const s = row.arrival_delta_max_s
  if (s == null) return '最坏情况可能迟到'
  return `最坏晚 ${Math.max(1, Math.ceil(s / 60))} 分钟`
}

const bestRow = computed(() => {
  if (!result.value?.best_id) return null
  return result.value.results.find((r) => r.id === result.value!.best_id) || null
})

function netClass(v: number) {
  return v > 0 ? 'pos' : v < 0 ? 'neg' : ''
}

function priorityLabel() {
  return { net: '净收益', extra_time: '绕行时间', extra_distance: '绕行距离' }[priority.value]
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <h3 class="card-title">原计划行程</h3>
        <PlacePicker v-model="origin" label="起点" placeholder="起点（默认家）" allow-reselect />
        <PlacePicker v-model="dest" label="终点" placeholder="终点（默认公司）" allow-reselect />
        <div class="trip-swap">
          <el-button size="small" text :icon="Switch" @click="swapTrip">交换起终点</el-button>
        </div>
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
            format="YYYY-MM-DD HH:mm"
            style="flex: 1"
          />
        </div>
        <div class="policy-grid">
          <div class="policy-cell">
            <span>原计划策略</span>
            <el-select v-model="baselinePolicy" size="small">
              <el-option v-for="(label, key) in POLICY_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
          </div>
          <div class="policy-cell">
            <span>去接乘客</span>
            <el-select v-model="pickupPolicy" size="small">
              <el-option v-for="(label, key) in POLICY_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
          </div>
          <div class="policy-cell">
            <span>送完乘客</span>
            <el-select v-model="finalPolicy" size="small">
              <el-option v-for="(label, key) in POLICY_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
          </div>
        </div>
        <div class="policy-hint">
          默认成本优先：优先少收费路线；可勾选避让条件，系统自动找满足条件的路线，找不到完全满足的方案时保留主方案。载客段默认按高速费承担方式自动选择，每单可改。
        </div>
        <RouteAvoidOptions v-model="avoid" />
        <div class="field-row">
          <span class="field-label">排序</span>
          <el-select v-model="priority" size="small" style="width: 120px">
            <el-option label="净收益优先" value="net" />
            <el-option label="绕行时间优先" value="extra_time" />
            <el-option label="绕行距离优先" value="extra_distance" />
          </el-select>
          <span class="field-label" style="width: 60px">数据源</span>
          <el-select v-model="provider" size="small" style="width: 100px">
            <el-option label="默认" value="auto" />
            <el-option label="高德" value="amap" />
            <el-option label="百度" value="baidu" />
            <el-option label="腾讯" value="tencent" />
            <el-option label="演示" value="mock" />
          </el-select>
        </div>
        <el-button type="primary" style="width: 100%" :loading="running" :icon="Position" @click="runCompare">
          运行对比（{{ selectedOrders.length }} 单）
        </el-button>
        <div v-if="running" style="margin-top: 8px">
          <el-progress :percentage="Math.round(progress * 100)" :stroke-width="8" />
        </div>
      </div>

      <div class="card">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px">
          <h3 class="card-title" style="margin: 0">候选订单</h3>
          <el-button type="primary" size="small" :icon="Plus" @click="openCreate">添加订单</el-button>
        </div>
        <el-empty v-if="orders.items.length === 0" description="暂无订单" :image-size="60" />
        <div v-for="o in orders.items" :key="o.id" class="order-item">
          <el-checkbox
            :model-value="selected.has(o.id)"
            @change="(v: any) => toggleOrder(o.id, v)"
          />
          <div class="order-info" @click="openEdit(o)">
            <div class="order-name">
              {{ o.name }}
              <el-tag size="small" effect="plain">{{ MODE_LABELS[o.mode] }}</el-tag>
              <el-tag size="small" effect="plain" type="info">{{ TOLL_OPTION_LABELS[o.toll_option] }}</el-tag>
              <el-tag v-if="o.deadline" size="small" effect="plain" type="warning">{{ o.deadline }} 前接到</el-tag>
            </div>
            <div class="order-route">
              {{ o.pickup_name || '上车点未设' }} → {{ o.dropoff_name || '下车点未设' }} · 收入 {{ fmtMoney(o.revenue, 0) }}
            </div>
            <div class="order-policy" @click.stop>
              <span class="order-policy-label">载客策略</span>
              <el-select
                :model-value="orderPolicyChoice(o)"
                size="small"
                style="width: 100px"
                @change="(v: any) => setOrderPolicy(o.id, v)"
              >
                <el-option label="自动" value="auto" />
                <el-option v-for="(label, key) in POLICY_LABELS" :key="key" :label="label" :value="key" />
              </el-select>
              <span class="muted">{{ orderPolicyHint(o) }}</span>
            </div>
          </div>
          <div class="order-actions">
            <el-button size="small" text :icon="Edit" @click="openEdit(o)" />
            <el-button size="small" text type="danger" :icon="Delete" @click="removeOrder(o)" />
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef" class="compare-map">
      <div v-if="!result" class="map-tip">设置行程与订单后运行对比；点击结果行在地图查看路线</div>
      <div v-else class="compare-panel">
        <div class="compare-summary">
          <div v-if="bestRow" class="best-banner">
            🏆 推荐：<b>{{ bestRow.name }}</b>
            · 净赚 {{ fmtMoney(bestRow.net_yuan) }}
            · 全程 {{ fmtDistance(bestRow.total_distance_m) }} / {{ rowDurationText(bestRow) }}
            · 绕行 {{ fmtDistance(bestRow.extra_distance_m) }} / {{ fmtDuration(bestRow.extra_duration_s) }}
            <el-tag size="small" effect="plain" type="success">
              载客 {{ policyLabel(bestRow.policy) }}{{ bestRow.policy_source === 'auto' ? '·自动' : '·手动' }}
            </el-tag>
            <el-tag v-if="bestRow.deadline_risk" size="small" effect="plain" type="warning">
              ⚠ {{ deadlineRiskText(bestRow) }}
            </el-tag>
            <template v-if="bestRow.deadline_dt">
              · 预计 {{ fmtTimeHHMM(bestRow.eta_pickup) }} 到上车点
              <template v-if="bestRow.deadline_risk">（最坏 {{ fmtTimeHHMM(bestRow.eta_pickup_max) }}）</template>
              · 需 {{ fmtTimeHHMM(bestRow.latest_depart) }} 前出发
              <template v-if="bestRow.deadline_risk && bestRow.latest_depart_safe">（保守 {{ fmtTimeHHMM(bestRow.latest_depart_safe) }}）</template>
            </template>
          </div>
          <div v-else class="best-banner warn">没有可行订单（全部截止时间不可达或数据缺失）</div>
          <div class="baseline-line">
            原计划（{{ policyLabel(result.baseline.policy) }}）：{{ fmtDistance(result.baseline.distance_m) }} / {{ durationText(result.baseline) }}
            · 成本 {{ fmtMoney(result.baseline.cost_yuan) }}
            · 自己行程：去接 {{ policyLabel(result.policies.pickup) }} / 送完 {{ policyLabel(result.policies.final) }}
            · 接客截止只看到达上车点
            · 按「{{ priorityLabel() }}」排序 · {{ result.provider === 'mock' ? '演示数据' : `数据源 ${result.provider}` }}
            <span v-if="ferryTag(result.baseline)" class="risk"> · {{ ferryTag(result.baseline) }}</span>
            <span v-if="avoidTag(result.baseline)" class="muted" :title="candidateDetail(result.baseline)"> · {{ avoidTag(result.baseline) }}</span>
            <span v-if="tradeoffTag(result.baseline)" class="muted"> · {{ tradeoffTag(result.baseline) }}</span>
            <span v-if="candidateTag(result.baseline)" class="muted" :title="candidateDetail(result.baseline)"> · {{ candidateTag(result.baseline) }}</span>
          </div>
        </div>
        <div class="result-table">
          <table>
            <thead>
              <tr>
                <th>订单</th><th>收入</th><th>全程成本</th><th>绕行</th><th>{{ costTotalDim ? '成本↑' : '油费↑' }}</th><th>路费</th><th>净赚</th><th>元/小时</th><th title="截止时间只约束到达乘客上车点">接客截止</th><th></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in result.results"
                :key="row.id"
                :class="{ best: row.id === result!.best_id, error: !!row.error }"
                @click="showRow(row)"
              >
                <td>
                  {{ row.name }}
                  <el-tag size="small" effect="plain">{{ MODE_LABELS[row.mode] }}</el-tag>
                  <el-tag v-if="!row.error" size="small" effect="plain" type="success" :title="row.policy_source === 'auto' ? '按高速费承担方式自动选择' : '手动指定'">
                    {{ policyLabel(row.policy) }}
                  </el-tag>
                  <el-tag v-if="!row.error && row.deadline_risk" size="small" effect="plain" type="warning" :title="deadlineRiskText(row)">
                    ⚠ 风险
                  </el-tag>
                </td>
                <td data-label="收入">{{ fmtMoney(row.revenue, 0) }}</td>
                <td data-label="全程成本">{{ fmtMoney(rowTotalCost(row)) }}</td>
                <td data-label="绕行">{{ fmtDistance(row.extra_distance_m) }} / {{ fmtDuration(row.extra_duration_s) }}</td>
                <td :data-label="costTotalDim ? '成本' : '油费'">{{ fmtMoney(row.fuel_delta_yuan) }}</td>
                <td data-label="路费">
                  <div>司机 {{ fmtMoney(row.toll_borne_yuan) }}</div>
                  <div v-if="(row.toll_passenger_yuan || 0) > 0" class="muted">乘客 {{ fmtMoney(row.toll_passenger_yuan) }}</div>
                  <div v-if="(row.toll_saving_yuan || 0) > 0" class="pos">省 {{ fmtMoney(row.toll_saving_yuan) }}</div>
                </td>
                <td data-label="净赚" :class="netClass(row.net_yuan)"><b>{{ fmtMoney(row.net_yuan) }}</b></td>
                <td data-label="元/小时">{{ row.net_per_hour_yuan != null ? fmtMoney(row.net_per_hour_yuan) : '—' }}</td>
                <td data-label="接客截止">
                  <span v-if="row.error" class="neg">{{ row.error }}</span>
                  <template v-else-if="row.deadline_dt">
                    <span :class="row.feasible ? 'pos' : 'neg'">
                      {{ row.feasible ? '✓ 可达' : '✗ 来不及' }}<template v-if="etaDeltaText(row)"> · {{ etaDeltaText(row) }}</template>
                    </span>
                    <div class="muted">
                      预计 {{ fmtTimeHHMM(row.eta_pickup) }} 到<template v-if="row.deadline_risk">（最坏 {{ fmtTimeHHMM(row.eta_pickup_max) }}）</template> / 要求 {{ fmtTimeHHMM(row.deadline_dt) }} 前
                    </div>
                    <div class="muted">
                      最晚 {{ fmtTimeHHMM(row.latest_depart) }} 出发<template v-if="row.deadline_risk && row.latest_depart_safe">（保守 {{ fmtTimeHHMM(row.latest_depart_safe) }}）</template>
                    </div>
                    <div v-if="row.deadline_risk" class="risk">{{ deadlineRiskText(row) }}</div>
                  </template>
                  <span v-else class="muted">无要求</span>
                </td>
                <td><el-button size="small" text type="primary">查看</el-button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="activeRow?.legs" class="legs-panel">
          <div class="legs-title">
            {{ activeRow.name }} · 完整行程
            <span class="legs-total">
              全程 {{ fmtDistance(activeRow.total_distance_m) }} / {{ rowDurationText(activeRow) }}
              · 成本 {{ fmtMoney(rowTotalCost(activeRow)) }}
            </span>
          </div>
          <div class="legs-baseline">
            原计划（{{ policyLabel(result.baseline.policy) }}）{{ fmtDistance(result.baseline.distance_m) }} / {{ durationText(result.baseline) }}
            · 成本 {{ fmtMoney(result.baseline.cost_yuan) }}
            · 绕行 {{ fmtSigned(activeRow.extra_distance_m / 1000, 1) }} km / {{ fmtSigned(activeRow.extra_duration_s / 60, 0) }} 分钟
            <span v-if="ferryTag(result.baseline)" class="risk"> · {{ ferryTag(result.baseline) }}</span>
            <span v-if="avoidTag(result.baseline)" class="muted" :title="candidateDetail(result.baseline)"> · {{ avoidTag(result.baseline) }}</span>
            <span v-if="tradeoffTag(result.baseline)" class="muted"> · {{ tradeoffTag(result.baseline) }}</span>
            <span v-if="candidateTag(result.baseline)" class="muted" :title="candidateDetail(result.baseline)"> · {{ candidateTag(result.baseline) }}</span>
          </div>
          <div class="legs-pickup">
            <template v-if="activeRow.deadline_dt">
              <b>接客时间：</b>
              {{ fmtTimeHHMM(result.depart_at) }} 出发 → 预计 {{ fmtTimeHHMM(activeRow.eta_pickup) }} 到达上车点
              <template v-if="activeRow.deadline_risk">（最坏 {{ fmtTimeHHMM(activeRow.eta_pickup_max) }}）</template>
              <span :class="activeRow.feasible ? 'pos' : 'neg'">{{ activeRow.feasible ? '✓ 可达' : '✗ 来不及' }}</span>
              <span v-if="!activeRow.feasible && etaDeltaText(activeRow)" class="neg">{{ etaDeltaText(activeRow) }}</span>
              <span v-if="activeRow.deadline_risk" class="risk">{{ deadlineRiskText(activeRow) }}</span>
              <span class="muted">（要求 {{ fmtTimeHHMM(activeRow.deadline_dt) }} 前；截止只看这一段，不含载客/送完）</span>
            </template>
            <template v-else><b>接客时间：</b><span class="muted">订单未设置接客截止</span></template>
          </div>
          <div v-for="(leg, i) in activeRow.legs" :key="i" class="leg-line">
            <span class="leg-dot" :style="{ background: LEG_COLORS[i] || '#409eff' }"></span>
            <span class="leg-label">{{ leg.label }}</span>
            <span>{{ fmtDistance(leg.distance_m) }} / {{ durationText(leg) }}</span>
            <span class="leg-cost">成本 {{ fmtMoney(leg.cost_yuan) }}</span>
            <span class="leg-policy">{{ policyLabel(leg.policy) }}</span>
            <span class="muted">
              {{ costTotalDim ? '成本' : '油' }} {{ fmtMoney(leg.fuel_yuan) }} + 路费 {{ fmtMoney(leg.toll_cost_yuan) }}<template v-if="leg.toll_distance_m">（收费 {{ fmtDistance(leg.toll_distance_m) }}）</template>
            </span>
            <span v-if="ferryTag(leg)" class="risk">{{ ferryTag(leg) }}</span>
            <span v-if="avoidTag(leg)" class="muted" :title="candidateDetail(leg)">{{ avoidTag(leg) }}</span>
            <span v-if="tradeoffTag(leg)" class="muted">{{ tradeoffTag(leg) }}</span>
            <span v-if="candidateTag(leg)" class="muted" :title="candidateDetail(leg)">{{ candidateTag(leg) }}</span>
          </div>
          <div
            v-if="(activeRow.toll_delta_yuan || 0) !== 0 || (activeRow.toll_passenger_yuan || 0) > 0"
            class="legs-toll"
          >
            路费变化 {{ fmtSigned(activeRow.toll_delta_yuan, 1) }} 元
            <template v-if="(activeRow.toll_borne_yuan || 0) > 0"> · 司机多承担 {{ fmtMoney(activeRow.toll_borne_yuan) }}</template>
            <template v-if="(activeRow.toll_saving_yuan || 0) > 0"> · 司机少花 {{ fmtMoney(activeRow.toll_saving_yuan) }}</template>
            <template v-if="(activeRow.toll_passenger_yuan || 0) > 0"> · 乘客承担 {{ fmtMoney(activeRow.toll_passenger_yuan) }}</template>
          </div>
          <div v-else class="legs-toll muted">与原计划路费相同</div>
        </div>
      </div>
    </MapContainer>

    <el-dialog
      v-model="dialog.visible"
      :title="dialog.id ? '编辑订单' : '添加订单'"
      width="480px"
      :modal="false"
      modal-penetrable
      :close-on-click-modal="false"
      class="order-dialog"
    >
      <div class="field-row">
        <span class="field-label">订单名</span>
        <el-input v-model="dialog.name" placeholder="如：乘客A / 早高峰单" style="flex: 1" />
      </div>
      <PlacePicker v-model="dialog.pickup" label="上车点" />
      <PlacePicker v-model="dialog.dropoff" label="下车点" />
      <div class="field-row">
        <span class="field-label">座位模式</span>
        <el-radio-group v-model="dialog.mode" size="small">
          <el-radio-button value="exclusive">独享</el-radio-button>
          <el-radio-button value="shared">拼座</el-radio-button>
        </el-radio-group>
      </div>
      <div class="field-row">
        <span class="field-label">订单收入</span>
        <el-input-number v-model="dialog.revenue" size="small" :min="0" :max="500" :step="5" />
        <span class="unit">元（按平台实际报价填写）</span>
      </div>
      <div class="field-row">
        <span class="field-label">高速费</span>
        <el-select v-model="dialog.toll_option" size="small" style="width: 220px">
          <el-option label="司机全担" value="driver_all" />
          <el-option label="对半分担" value="share_50" />
          <el-option label="乘客承担（订单价已含）" value="passenger_pays" />
        </el-select>
      </div>
      <div class="field-row">
        <span class="field-label">到达截止</span>
        <el-time-picker
          v-model="dialog.deadline"
          value-format="HH:mm"
          format="HH:mm"
          size="small"
          placeholder="需在此前到达乘客上车点"
        />
      </div>
      <div class="field-row">
        <span class="field-label">备注</span>
        <el-input v-model="dialog.notes" placeholder="选填" style="flex: 1" />
      </div>
      <template #footer>
        <el-button @click="dialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="dialog.saving" @click="saveOrder">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.order-item { display: flex; align-items: flex-start; gap: 4px; padding: 6px 0; border-bottom: 1px dashed var(--el-border-color-lighter); }
.order-info { flex: 1; cursor: pointer; min-width: 0; }
.order-name { font-size: 13px; font-weight: 600; display: flex; gap: 4px; align-items: center; flex-wrap: wrap; }
.order-route { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
.order-policy { display: flex; align-items: center; gap: 6px; margin-top: 5px; }
.order-policy-label { font-size: 11px; color: var(--el-text-color-secondary); white-space: nowrap; }
.order-actions { flex-shrink: 0; }
.trip-swap { text-align: right; margin: -4px 0 8px; }

.policy-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 4px 0 6px; }
.policy-cell { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.policy-cell > span { font-size: 11px; color: var(--el-text-color-secondary); }
.policy-hint { font-size: 11px; line-height: 1.5; color: var(--el-text-color-secondary); margin-bottom: 8px; }

.compare-panel { position: absolute; inset: auto 12px 12px 12px; z-index: 600; max-height: 58%; overflow-y: auto; }
.compare-summary { margin-bottom: 8px; }
.best-banner { background: #fff; border-radius: 6px; padding: 8px 12px; box-shadow: 0 1px 6px rgba(0,0,0,.15); font-size: 13px; line-height: 1.7; }
.best-banner.warn { color: var(--el-color-warning); }
.baseline-line { font-size: 12px; color: var(--el-text-color-secondary); background: rgba(255,255,255,.94); border-radius: 6px; padding: 5px 8px; margin-top: 5px; box-shadow: 0 1px 6px rgba(0,0,0,.12); line-height: 1.6; }
.result-table { background: #fff; border-radius: 6px; box-shadow: 0 1px 6px rgba(0,0,0,.15); overflow-x: auto; }
.result-table table { width: 100%; border-collapse: collapse; font-size: 12px; }
.result-table th, .result-table td { padding: 6px 8px; text-align: left; border-bottom: 1px solid var(--el-border-color-lighter); white-space: nowrap; }
.result-table th { background: var(--el-fill-color-light); font-weight: 600; }
.result-table tr { cursor: pointer; }
.result-table tr:hover { background: var(--el-fill-color-light); }
.result-table tr.best { background: var(--el-color-success-light-9); }
.result-table tr.error { color: var(--el-text-color-placeholder); }
.pos { color: var(--el-color-success); }
.neg { color: var(--el-color-danger); }
.warn { color: var(--el-color-warning); }
.risk { color: var(--el-color-warning); font-weight: 500; }
.muted { color: var(--el-text-color-secondary); font-size: 11px; }
.unit { font-size: 12px; color: var(--el-text-color-secondary); }
.legs-panel { background: #fff; border-radius: 6px; padding: 8px 12px; margin-top: 8px; box-shadow: 0 1px 6px rgba(0,0,0,.15); font-size: 12px; }
.legs-title { font-weight: 600; margin-bottom: 4px; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; }
.legs-total { font-weight: 400; color: var(--el-text-color-regular); }
.legs-baseline { color: var(--el-text-color-secondary); font-size: 11px; margin-bottom: 4px; }
.legs-pickup { font-size: 12px; margin: 4px 0 5px; padding: 4px 6px; background: var(--el-fill-color-lighter); border-radius: 4px; line-height: 1.6; }
.leg-line { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; margin: 3px 0; }
.leg-label { font-weight: 600; }
.leg-cost { color: var(--el-text-color-regular); }
.leg-policy { padding: 0 5px; border-radius: 3px; background: var(--el-fill-color); color: var(--el-text-color-secondary); font-size: 11px; }
.legs-toll { margin-top: 5px; padding-top: 5px; border-top: 1px dashed var(--el-border-color-lighter); }
.leg-dot { width: 10px; height: 4px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
</style>
