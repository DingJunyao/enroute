<script setup lang="ts">
/** 订单对比选优：原计划行程 + 候选订单 → 绕行/成本/收益/截止时间 全维度对比。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Edit, Delete, Position } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import PlacePicker, { type PickedPoint } from '../components/PlacePicker.vue'
import { useOrdersStore } from '../stores/orders'
import { useConfigStore } from '../stores/config'
import { usePlacesStore } from '../stores/places'
import { pollJob, startCompare } from '../api'
import type { CompareResult, CompareRow, Policy } from '../types'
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
import type { OverlaySpec } from '../map'

const orders = useOrdersStore()
const config = useConfigStore()
const places = usePlacesStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const origin = ref<PickedPoint | null>(null)
const dest = ref<PickedPoint | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const policy = ref<Policy>('time')
const priority = ref<'net' | 'extra_time' | 'extra_distance'>('net')
const provider = ref<string>('auto')
const selected = ref<Set<number>>(new Set())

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
  selected.value = new Set(orders.items.map((o) => o.id))
  // 默认行程：家 → 公司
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
  drawOrderPoints()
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
      provider: provider.value === 'auto' ? undefined : provider.value,
    })
    result.value = await pollJob<CompareResult>(job_id, (p) => (progress.value = p))
    drawTrip()
    drawOrderPoints()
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
  // 选中订单三段腿
  const colors = ['#409eff', '#67c23a', '#e6a23c']
  row.legs?.forEach((leg, i) => {
    if (leg.path.length > 1) {
      specs.push({
        kind: 'polyline', group: 'compare', id: `leg-${i}`,
        points: leg.path.map(([lng, lat]) => ({ lng, lat })),
        opts: { color: colors[i], weight: 5, opacity: 0.95 },
      })
    }
  })
  specs.push(
    { kind: 'marker', group: 'compare', id: 'o', pos: { lng: origin.value!.lng!, lat: origin.value!.lat! }, opts: { label: origin.value!.name || '起点', color: '#f56c6c' } },
    { kind: 'marker', group: 'compare', id: 'd', pos: { lng: dest.value!.lng!, lat: dest.value!.lat! }, opts: { label: dest.value!.name || '终点', color: '#f56c6c' } },
  )
  if (row.pickup?.lng) specs.push({ kind: 'marker', group: 'compare', id: 'p', pos: { lng: row.pickup.lng, lat: row.pickup.lat }, opts: { label: '上车', color: '#67c23a' } })
  if (row.dropoff?.lng) specs.push({ kind: 'marker', group: 'compare', id: 'q', pos: { lng: row.dropoff.lng, lat: row.dropoff.lat }, opts: { label: '下车', color: '#e6a23c' } })
  mapRef.value?.setOverlays('compare', specs)
  const pts: any[] = [origin.value, dest.value]
  if (row.pickup?.lng) pts.push(row.pickup)
  if (row.dropoff?.lng) pts.push(row.dropoff)
  setTimeout(() => mapRef.value?.fitPoints(pts.filter((p) => p?.lng != null)), 100)
}

function drawTrip() {
  if (!origin.value?.lng || !dest.value?.lng) return
  mapRef.value?.setOverlays('compare', [
    { kind: 'marker', group: 'compare', id: 'o', pos: { lng: origin.value.lng!, lat: origin.value.lat! }, opts: { label: origin.value.name || '起点', color: '#f56c6c' } },
    { kind: 'marker', group: 'compare', id: 'd', pos: { lng: dest.value.lng!, lat: dest.value.lat! }, opts: { label: dest.value.name || '终点', color: '#f56c6c' } },
  ])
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
            format="YYYY-MM-DD HH:mm"
            style="flex: 1"
          />
        </div>
        <div class="field-row">
          <span class="field-label">优先级</span>
          <el-select v-model="priority" size="small" style="width: 130px">
            <el-option label="净收益优先" value="net" />
            <el-option label="绕行时间优先" value="extra_time" />
            <el-option label="绕行距离优先" value="extra_distance" />
          </el-select>
          <span class="field-label" style="width: 70px">数据源</span>
          <el-select v-model="provider" size="small" style="width: 110px">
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
            @change="(v: any) => (v ? selected.add(o.id) : selected.delete(o.id))"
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
          </div>
          <div class="order-actions">
            <el-button size="small" text :icon="Edit" @click="openEdit(o)" />
            <el-button size="small" text type="danger" :icon="Delete" @click="removeOrder(o)" />
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div v-if="!result" class="map-tip">设置行程与订单后运行对比；点击结果行在地图查看路线</div>
      <div v-else class="compare-panel">
        <div class="compare-summary">
          <div v-if="bestRow" class="best-banner">
            🏆 推荐：<b>{{ bestRow.name }}</b>
            · 净赚 {{ fmtMoney(bestRow.net_yuan) }}
            · 绕行 {{ fmtDistance(bestRow.extra_distance_m) }} / {{ fmtDuration(bestRow.extra_duration_s) }}
            <template v-if="bestRow.deadline_dt">· 需 {{ fmtTimeHHMM(bestRow.latest_depart) }} 前出发</template>
          </div>
          <div v-else class="best-banner warn">没有可行订单（全部截止时间不可达或数据缺失）</div>
          <div class="baseline-line">
            原计划：{{ fmtDistance(result.baseline.distance_m) }} / {{ fmtDuration(result.baseline.duration_s) }}
            · 按「{{ priorityLabel() }}」排序 · {{ result.provider === 'mock' ? '演示数据' : `数据源 ${result.provider}` }}
          </div>
        </div>
        <div class="result-table">
          <table>
            <thead>
              <tr>
                <th>订单</th><th>收入</th><th>绕行</th><th>油费↑</th><th>高速</th><th>净赚</th><th>元/小时</th><th>截止</th><th></th>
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
                </td>
                <td>{{ fmtMoney(row.revenue, 0) }}</td>
                <td>{{ fmtDistance(row.extra_distance_m) }} / {{ fmtDuration(row.extra_duration_s) }}</td>
                <td>{{ fmtMoney(row.fuel_delta_yuan) }}</td>
                <td>
                  {{ fmtMoney(row.toll_borne_yuan) }}
                  <span v-if="row.toll_option === 'passenger_pays'" class="muted">(乘客出)</span>
                </td>
                <td :class="netClass(row.net_yuan)"><b>{{ fmtMoney(row.net_yuan) }}</b></td>
                <td>{{ row.net_per_hour_yuan != null ? fmtMoney(row.net_per_hour_yuan) : '—' }}</td>
                <td>
                  <span v-if="row.error" class="neg">{{ row.error }}</span>
                  <template v-else-if="row.deadline_dt">
                    <span :class="row.feasible ? 'pos' : 'neg'">{{ row.feasible ? '✓ 可达' : '✗ 来不及' }}</span>
                    <div class="muted">最晚 {{ fmtTimeHHMM(row.latest_depart) }} 出发</div>
                  </template>
                  <span v-else class="muted">无要求</span>
                </td>
                <td><el-button size="small" text type="primary">查看</el-button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="activeRow?.legs" class="legs-panel">
          <div class="legs-title">{{ activeRow.name }} · 分段明细</div>
          <div v-for="(leg, i) in activeRow.legs" :key="i" class="leg-line">
            <span class="leg-dot" :style="{ background: ['#409eff', '#67c23a', '#e6a23c'][i] }"></span>
            {{ leg.label }}：{{ fmtDistance(leg.distance_m) }} / {{ fmtDuration(leg.duration_s) }}
          </div>
        </div>
      </div>
    </MapContainer>

    <el-dialog
      v-model="dialog.visible"
      :title="dialog.id ? '编辑订单' : '添加订单'"
      width="480px"
      :modal="false"
      :close-on-click-modal="false"
     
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
.order-actions { flex-shrink: 0; }

.compare-panel { position: absolute; inset: auto 12px 12px 12px; z-index: 600; max-height: 46%; overflow-y: auto; }
.compare-summary { margin-bottom: 8px; }
.best-banner { background: #fff; border-radius: 6px; padding: 8px 12px; box-shadow: 0 1px 6px rgba(0,0,0,.15); font-size: 13px; }
.best-banner.warn { color: var(--el-color-warning); }
.baseline-line { font-size: 12px; color: var(--el-text-color-secondary); padding: 4px 4px 0; }
.result-table { background: #fff; border-radius: 6px; box-shadow: 0 1px 6px rgba(0,0,0,.15); overflow: hidden; }
.result-table table { width: 100%; border-collapse: collapse; font-size: 12px; }
.result-table th, .result-table td { padding: 6px 8px; text-align: left; border-bottom: 1px solid var(--el-border-color-lighter); white-space: nowrap; }
.result-table th { background: var(--el-fill-color-light); font-weight: 600; }
.result-table tr { cursor: pointer; }
.result-table tr:hover { background: var(--el-fill-color-light); }
.result-table tr.best { background: var(--el-color-success-light-9); }
.result-table tr.error { color: var(--el-text-color-placeholder); }
.pos { color: var(--el-color-success); }
.neg { color: var(--el-color-danger); }
.muted { color: var(--el-text-color-secondary); font-size: 11px; }
.unit { font-size: 12px; color: var(--el-text-color-secondary); }
.legs-panel { background: #fff; border-radius: 6px; padding: 8px 12px; margin-top: 8px; box-shadow: 0 1px 6px rgba(0,0,0,.15); font-size: 12px; }
.legs-title { font-weight: 600; margin-bottom: 4px; }
.leg-line { display: flex; align-items: center; gap: 6px; margin: 2px 0; }
.leg-dot { width: 10px; height: 4px; border-radius: 2px; display: inline-block; }
</style>
