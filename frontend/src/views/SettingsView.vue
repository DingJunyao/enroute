<script setup lang="ts">
/** 设置页：服务商 key（管理员）/ 默认项（管理员）/ 成本参数（每用户）/ 时段系数（每用户）/ 账号 / 注册管理（管理员）/ 数据导入导出。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import { useConfigStore } from '../stores/config'
import {
  changePasswordApi, createInviteCodes, exportData, fetchAuthSettings, importData,
  listInviteCodes, revokeInviteCode, saveAuthSettings,
} from '../api'
import { TILE_SOURCES } from '../map'
import TimeFactorEditor from '../components/TimeFactorEditor.vue'
import type { InviteCodeItem, RegMode } from '../types'

const auth = useAuthStore()
const config = useConfigStore()
const isAdmin = computed(() => auth.isAdmin)

// 服务商字段编辑状态（空 = 未改动）
const edited = reactive<Record<string, Record<string, string>>>({})
const testing = ref<Record<string, boolean>>({})
const testResult = ref<Record<string, { ok: boolean; message: string }>>({})

const PROVIDER_FIELDS: Record<string, Array<{ key: string; label: string; hint: string }>> = {
  amap: [
    { key: 'ws_key', label: 'Web服务 Key', hint: '驾车规划/搜索（服务端调用）' },
    { key: 'jsapi_key', label: 'JSAPI Key', hint: '前端地图显示（可选引擎）' },
    { key: 'jsapi_security', label: 'JSAPI 安全密钥', hint: '与 JSAPI Key 配套' },
  ],
  baidu: [
    { key: 'ws_ak', label: '服务端 AK', hint: '方向 API（需配 IP 白名单）' },
    { key: 'jsapi_ak', label: '浏览器端 AK', hint: '前端显示（可选）' },
  ],
  tencent: [
    { key: 'ws_key', label: 'WebService Key', hint: '路线规划/搜索' },
    { key: 'jsapi_key', label: 'JSAPI Key', hint: '前端显示（可选）' },
  ],
  mock: [],
}

const defaultsForm = computed(() => config.defaults)

const settingsForm = reactive({
  vehicle_type: 'fuel',
  consumption_per_100: 7.5,
  unit_price: 8.0,
  cost_dim: 'energy' as 'energy' | 'total',
  cost_per_km_total: 1.0,
  toll_price_per_km: 0.45,
  rideshare_price_per_km: 1.2,
})

const ferryForm = reactive({
  ferry_headway_min: 20,
  ferry_wait_buffer_min: 5,
})

const isFuel = computed(() => settingsForm.vehicle_type === 'fuel')

/** 每公里能耗成本（元/km）= 能耗 × 单价 / 100；直接编辑时按当前单价反推能耗。 */
const energyPerKm = computed({
  get: () => Math.round(settingsForm.consumption_per_100 * settingsForm.unit_price * 10) / 1000,
  set: (v: number | undefined) => {
    if (!v || v <= 0 || settingsForm.unit_price <= 0) return
    settingsForm.consumption_per_100 = Math.round((v * 100 / settingsForm.unit_price) * 100) / 100
  },
})

onMounted(async () => {
  if (!config.loaded) await config.fetch()
  syncSettingsForm()
  loadAdminAuth()
})

function syncSettingsForm() {
  const s = config.settings
  settingsForm.vehicle_type = s.vehicle_type || 'fuel'
  settingsForm.consumption_per_100 = s.consumption_per_100 ?? 7.5
  settingsForm.unit_price = s.unit_price ?? 8.0
  settingsForm.cost_dim = s.cost_dim === 'total' ? 'total' : 'energy'
  settingsForm.cost_per_km_total = s.cost_per_km_total ?? 1.0
  settingsForm.toll_price_per_km = s.toll_price_per_km ?? 0.45
  settingsForm.rideshare_price_per_km = s.rideshare_price_per_km ?? 1.2
  ferryForm.ferry_headway_min = s.ferry_headway_min ?? 20
  ferryForm.ferry_wait_buffer_min = s.ferry_wait_buffer_min ?? 5
}

function fieldEdited(pid: string, key: string): boolean {
  return edited[pid]?.[key] !== undefined
}

async function saveKeys() {
  const providers: any = {}
  for (const [pid, fields] of Object.entries(edited)) {
    for (const [key, val] of Object.entries(fields)) {
      providers[pid] = providers[pid] || {}
      providers[pid][key] = val === '' ? null : val // 空 = 清除该字段
    }
  }
  if (!Object.keys(providers).length) {
    ElMessage.info('没有改动')
    return
  }
  await config.saveConfig({ providers })
  Object.keys(edited).forEach((pid) => delete edited[pid])
  ElMessage.success('已保存')
}

async function saveDefaults() {
  await config.saveConfig({ defaults: { ...defaultsForm.value } })
  ElMessage.success('已保存默认项')
}

async function saveCost() {
  await config.saveSettings({ ...settingsForm })
  ElMessage.success('已保存成本参数')
}

async function saveFerry() {
  await config.saveSettings({ ...ferryForm })
  ElMessage.success('已保存轮渡等待参数')
}

async function onFactorsChange(wd: number[] | null, we: number[] | null) {
  await config.saveSettings({ time_factors_weekday: wd, time_factors_weekend: we })
  ElMessage.success('已保存时段系数')
}

async function testProvider(pid: string) {
  testing.value[pid] = true
  try {
    const res = await config.testProvider(pid)
    testResult.value[pid] = { ok: res.ok, message: res.message + (res.ok ? ` (${res.elapsed_ms}ms, ${res.sample?.distance_m}m)` : '') }
  } catch (err: any) {
    testResult.value[pid] = { ok: false, message: err.message }
  } finally {
    testing.value[pid] = false
  }
}

// ---- 数据导入导出 ----
const includeKeys = ref(false)
const importMode = ref<'merge' | 'replace'>('merge')
const fileInput = ref<HTMLInputElement | null>(null)

// ---- 账号：修改密码 ----
const pwdForm = reactive({ old_password: '', new_password: '', confirm: '' })
const pwdRef = ref()
const pwdLoading = ref(false)

const pwdRules = {
  old_password: [{ required: true, message: '请输入原密码', trigger: 'blur' }],
  new_password: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 6, message: '新密码至少 6 位', trigger: 'blur' },
  ],
  confirm: [
    {
      validator: (_: unknown, value: string, cb: (err?: Error) => void) => {
        if (value !== pwdForm.new_password) cb(new Error('两次输入的新密码不一致'))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}

async function changePassword() {
  const valid = await pwdRef.value?.validate().then(() => true).catch(() => false)
  if (!valid) return
  pwdLoading.value = true
  try {
    await changePasswordApi(pwdForm.old_password, pwdForm.new_password)
    ElMessage.success('密码已修改，其它设备需重新登录')
    pwdForm.old_password = pwdForm.new_password = pwdForm.confirm = ''
  } catch (err: any) {
    ElMessage.error(err.message || '修改失败')
  } finally {
    pwdLoading.value = false
  }
}

// ---- 管理员：注册模式与邀请码 ----
const regMode = ref<RegMode>('closed')
const inviteCodes = ref<InviteCodeItem[]>([])
const genLoading = ref(false)
const MODE_LABELS: Record<RegMode, string> = { open: '开放注册', invite: '邀请码注册', closed: '关闭注册' }

async function loadAdminAuth() {
  if (!isAdmin.value) return
  try {
    regMode.value = (await fetchAuthSettings()).mode
    inviteCodes.value = await listInviteCodes()
  } catch (err: any) {
    ElMessage.error(err.message || '读取注册设置失败')
  }
}

async function onRegModeChange(mode: RegMode) {
  try {
    await saveAuthSettings(mode)
    ElMessage.success(`已切换为「${MODE_LABELS[mode]}」`)
  } catch (err: any) {
    ElMessage.error(err.message || '保存失败')
    regMode.value = (await fetchAuthSettings()).mode
  }
}

async function genCodes() {
  genLoading.value = true
  try {
    const created = await createInviteCodes(5)
    inviteCodes.value = [...created, ...inviteCodes.value]
    ElMessage.success('已生成 5 个邀请码')
  } catch (err: any) {
    ElMessage.error(err.message || '生成失败')
  } finally {
    genLoading.value = false
  }
}

async function revokeCode(row: InviteCodeItem) {
  try {
    await revokeInviteCode(row.id)
    inviteCodes.value = inviteCodes.value.filter((c) => c.id !== row.id)
    ElMessage.success('已删除')
  } catch (err: any) {
    ElMessage.error(err.message || '删除失败')
  }
}

async function copyCode(code: string) {
  try {
    await navigator.clipboard.writeText(code)
    ElMessage.success(`已复制 ${code}`)
  } catch {
    ElMessage.info(code)
  }
}

async function doExport() {
  try {
    const data = await exportData(includeKeys.value)
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `enroute-export-${new Date().toISOString().slice(0, 10)}.json`
    a.click()
    URL.revokeObjectURL(a.href)
  } catch (err: any) {
    ElMessage.error(err.message)
  }
}

function pickFile() {
  fileInput.value?.click()
}

async function onFile(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    const data = JSON.parse(await file.text())
    if (importMode.value === 'replace') {
      await ElMessageBox.confirm('替换模式将清空你名下的地点、订单与分析记录，确定？', '导入确认', { type: 'warning' })
    }
    const res = await importData(data, importMode.value)
    ElMessage.success(`导入成功：地点 ${res.counts.places}，订单 ${res.counts.orders}，分析 ${res.counts.analyses}`)
  } catch (err: any) {
    if (err !== 'cancel') ElMessage.error(err.message || '导入失败')
  } finally {
    input.value = ''
  }
}
</script>

<template>
  <div class="settings-shell">
    <el-alert
      v-if="!isAdmin"
      type="info"
      :closable="false"
      show-icon
      title="服务商凭据与默认项由管理员统一配置；车辆成本、时段系数等参数按账号独立设置。"
    />

    <div v-if="isAdmin" class="card">
      <h3 class="card-title">地图数据服务商</h3>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="Web 服务凭据用于后端路径规划/搜索；JSAPI 凭据仅前端地图显示用。任一 Web 服务凭据就绪即出真实数据，全未配置则演示模式。"
      />
      <div v-for="pid in ['amap', 'baidu', 'tencent']" :key="pid" class="provider-block">
        <div class="provider-head">
          <span class="provider-name">{{ config.providerViews[pid]?.meta?.label || pid }}</span>
          <el-tag size="small" :type="config.providerViews[pid]?.ws_ready ? 'success' : 'info'" effect="plain">
            {{ config.providerViews[pid]?.ws_ready ? '就绪' : '未配置' }}
          </el-tag>
          <el-button size="small" text :loading="testing[pid]" @click="testProvider(pid)">自检</el-button>
          <span v-if="testResult[pid]" :class="testResult[pid].ok ? 'test-ok' : 'test-fail'">
            {{ testResult[pid].message }}
          </span>
        </div>
        <div v-for="f in PROVIDER_FIELDS[pid]" :key="f.key" class="key-row">
          <span class="field-label">{{ f.label }}</span>
          <el-input
            size="small"
            :model-value="fieldEdited(pid, f.key) ? edited[pid][f.key] : (config.providerViews[pid]?.[f.key] || '')"
            :placeholder="config.providerViews[pid]?.[f.key] ? `已设置（${config.providerViews[pid][f.key]}）· 输入覆盖，清空保存=清除` : f.hint"
            style="flex: 1"
            clearable
            @input="(v: string) => { (edited[pid] = edited[pid] || {})[f.key] = v }"
          />
        </div>
        <div class="cap-line">
          能力：
          <el-tag v-if="config.providerViews[pid]?.meta?.capabilities?.realtime_traffic" size="small" effect="plain">实时路况</el-tag>
          <el-tag v-if="config.providerViews[pid]?.meta?.capabilities?.toll_amount" size="small" effect="plain">高速费金额</el-tag>
          <el-tag v-else-if="config.providerViews[pid]?.meta?.capabilities?.toll_distance" size="small" effect="plain">收费里程估算</el-tag>
          <el-tag size="small" effect="plain">POI 搜索</el-tag>
          <el-tag size="small" effect="plain" type="info">并发 {{ config.providerViews[pid]?.meta?.concurrency }}</el-tag>
        </div>
      </div>
      <el-button type="primary" size="small" @click="saveKeys">保存凭据</el-button>
    </div>

    <div v-if="isAdmin" class="card">
      <h3 class="card-title">默认项</h3>
      <div class="field-row">
        <span class="field-label">规划数据源</span>
        <el-select v-model="defaultsForm.routing_provider" size="small" style="width: 200px" @change="saveDefaults">
          <el-option label="自动（高德→百度→腾讯）" value="auto" />
          <el-option label="高德" value="amap" />
          <el-option label="百度" value="baidu" />
          <el-option label="腾讯" value="tencent" />
          <el-option label="演示模式" value="mock" />
        </el-select>
      </div>
      <div class="field-row">
        <span class="field-label">显示引擎</span>
        <el-radio-group v-model="defaultsForm.display_engine" size="small" @change="saveDefaults">
          <el-radio-button value="leaflet">Leaflet 瓦片（默认）</el-radio-button>
          <el-radio-button value="amap">高德 JSAPI（需 key）</el-radio-button>
        </el-radio-group>
      </div>
      <div class="field-row">
        <span class="field-label">瓦片源</span>
        <el-select v-model="defaultsForm.tile_source" size="small" style="width: 220px" @change="saveDefaults">
          <el-option v-for="s in TILE_SOURCES" :key="s.id" :value="s.id" :label="s.label" />
        </el-select>
      </div>
      <div class="field-row">
        <span class="field-label">天地图 tk</span>
        <el-input
          v-model="defaultsForm.tianditu_tk"
          size="small"
          placeholder="瓦片源选天地图时必填（免费申请）"
          style="width: 320px"
        />
      </div>
      <div class="field-row">
        <span class="field-label">默认城市</span>
        <el-input v-model="defaultsForm.city" size="small" placeholder="POI 搜索城市，如：北京" style="width: 220px" />
      </div>
      <el-button type="primary" size="small" @click="saveDefaults">保存默认项</el-button>
    </div>

    <div class="card">
      <h3 class="card-title">车辆与成本（行车成本按你提供的参数计算，高速费按导航结果）</h3>
      <div class="field-row">
        <span class="field-label">车辆类型</span>
        <el-radio-group v-model="settingsForm.vehicle_type" size="small">
          <el-radio-button value="fuel">油车</el-radio-button>
          <el-radio-button value="ev">电车</el-radio-button>
        </el-radio-group>
      </div>
      <div class="field-row">
        <span class="field-label">计算维度</span>
        <el-radio-group v-model="settingsForm.cost_dim" size="small">
          <el-radio-button value="energy">仅能耗</el-radio-button>
          <el-radio-button value="total">全成本</el-radio-button>
        </el-radio-group>
        <span class="unit">{{ settingsForm.cost_dim === 'total' ? '绕行/接单成本按每公里总用车成本计' : '绕行/接单成本仅按油费/电费计' }}</span>
      </div>
      <div class="field-row">
        <span class="field-label">每公里{{ isFuel ? '油费' : '电费' }}</span>
        <el-input-number v-model="energyPerKm" size="small" :min="0.01" :max="10" :step="0.05" />
        <span class="unit">元/km（修改后按当前{{ isFuel ? '油价' : '电价' }}反推{{ isFuel ? '油耗' : '电耗' }}）</span>
      </div>
      <div class="field-row">
        <span class="field-label">{{ isFuel ? '油耗 (L/100km)' : '电耗 (kWh/100km)' }}</span>
        <el-input-number v-model="settingsForm.consumption_per_100" size="small" :min="1" :max="30" :step="0.5" />
      </div>
      <div class="field-row">
        <span class="field-label">{{ isFuel ? '油价 (元/L)' : '电价 (元/kWh)' }}</span>
        <el-input-number v-model="settingsForm.unit_price" size="small" :min="0.1" :max="20" :step="0.1" />
      </div>
      <div class="field-row">
        <span class="field-label">每公里总用车成本</span>
        <el-input-number v-model="settingsForm.cost_per_km_total" size="small" :min="0.05" :max="10" :step="0.05" />
        <span class="unit">元/km（含能耗、维保、折旧、保险等；「全成本」维度按此计算）</span>
      </div>
      <div class="field-row">
        <span class="field-label">高速费单价</span>
        <el-input-number v-model="settingsForm.toll_price_per_km" size="small" :min="0" :max="2" :step="0.05" />
        <span class="unit">元/km（仅有收费里程无金额时估算用）</span>
      </div>
      <div class="field-row">
        <span class="field-label">参考单价</span>
        <el-input-number v-model="settingsForm.rideshare_price_per_km" size="small" :min="0.2" :max="5" :step="0.1" />
        <span class="unit">元/km（顺风车单价参考，填订单收入时可快速估算）</span>
      </div>
      <el-button type="primary" size="small" @click="saveCost">保存成本参数</el-button>
    </div>

    <div class="card">
      <h3 class="card-title">时段路况系数</h3>
      <TimeFactorEditor
        :weekday="config.time_model?.weekday ?? []"
        :weekend="config.time_model?.weekend ?? []"
        @change="onFactorsChange"
      />
    </div>

    <div class="card">
      <h3 class="card-title">轮渡等待</h3>
      <div class="field-row">
        <span class="field-label">班次间隔</span>
        <el-input-number v-model="ferryForm.ferry_headway_min" size="small" :min="0" :max="180" :step="1" />
        <span class="unit">分钟（0 = 不估算等待）</span>
      </div>
      <div class="field-row">
        <span class="field-label">额外缓冲</span>
        <el-input-number v-model="ferryForm.ferry_wait_buffer_min" size="small" :min="0" :max="120" :step="1" />
        <span class="unit">分钟</span>
      </div>
      <div class="field-row">
        <span class="unit">期望等待 = 间隔/2 + 缓冲；最坏等待 = 间隔 + 缓冲。轮渡等待只影响时间，不计入油费/路费。</span>
      </div>
      <el-button type="primary" size="small" @click="saveFerry">保存轮渡等待参数</el-button>
    </div>

    <div class="card">
      <h3 class="card-title">账号</h3>
      <div class="field-row">
        <span class="field-label">当前账号</span>
        <span class="unit">{{ auth.user?.username }}<el-tag v-if="isAdmin" size="small" type="danger" effect="plain" style="margin-left: 6px">管理员</el-tag></span>
      </div>
      <el-form ref="pwdRef" :model="pwdForm" :rules="pwdRules" label-width="88px" style="max-width: 420px">
        <el-form-item label="原密码" prop="old_password">
          <el-input v-model="pwdForm.old_password" type="password" show-password />
        </el-form-item>
        <el-form-item label="新密码" prop="new_password">
          <el-input v-model="pwdForm.new_password" type="password" show-password placeholder="至少 6 位" />
        </el-form-item>
        <el-form-item label="确认新密码" prop="confirm">
          <el-input v-model="pwdForm.confirm" type="password" show-password />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="small" :loading="pwdLoading" @click="changePassword">修改密码</el-button>
        </el-form-item>
      </el-form>
      <div class="unit" style="margin-top: -6px">修改密码后其它已登录设备会退出，当前设备保持登录。</div>
    </div>

    <div v-if="isAdmin" class="card">
      <h3 class="card-title">注册与邀请码</h3>
      <div class="field-row">
        <span class="field-label">注册模式</span>
        <el-radio-group :model-value="regMode" size="small" @change="(m: any) => onRegModeChange(m)">
          <el-radio-button value="open">开放注册</el-radio-button>
          <el-radio-button value="invite">邀请码注册</el-radio-button>
          <el-radio-button value="closed">关闭注册</el-radio-button>
        </el-radio-group>
      </div>
      <div class="unit" style="margin-bottom: 10px">
        首个注册的账号是管理员。开放注册后任何打开页面的人都能建号；邀请码模式需在下方生成并分发。
      </div>
      <div class="field-row">
        <el-button size="small" type="primary" :loading="genLoading" @click="genCodes">生成 5 个邀请码</el-button>
        <span class="unit">已用 {{ inviteCodes.filter((c) => c.used_by).length }} / {{ inviteCodes.length }}</span>
      </div>
      <el-table v-if="inviteCodes.length" :data="inviteCodes" size="small" style="max-width: 420px">
        <el-table-column label="邀请码" prop="code" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag v-if="row.used_by" size="small" type="info" effect="plain">已使用</el-tag>
            <el-tag v-else size="small" type="success" effect="plain">未使用</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button link size="small" @click="copyCode(row.code)">复制</el-button>
            <el-button v-if="!row.used_by" link size="small" type="danger" @click="revokeCode(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div class="card">
      <h3 class="card-title">数据备份</h3>
      <div class="field-row">
        <el-checkbox v-if="isAdmin" v-model="includeKeys">包含服务商凭据（敏感）</el-checkbox>
        <el-button size="small" @click="doExport">导出 JSON</el-button>
        <span class="unit">导出内容：你名下的地点、订单、分析记录与成本设置</span>
      </div>
      <div class="field-row">
        <el-radio-group v-model="importMode" size="small">
          <el-radio-button value="merge">合并导入</el-radio-button>
          <el-radio-button value="replace">替换导入</el-radio-button>
        </el-radio-group>
        <el-button size="small" @click="pickFile">选择文件导入</el-button>
        <input ref="fileInput" type="file" accept="application/json" style="display: none" @change="onFile" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.settings-shell { height: 100%; overflow-y: auto; display: flex; flex-direction: column; gap: 12px; max-width: 860px; margin: 0 auto; }
.provider-block { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 10px 12px; margin-bottom: 10px; }
.provider-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.provider-name { font-weight: 600; font-size: 14px; }
.key-row { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.cap-line { margin-top: 6px; display: flex; gap: 6px; align-items: center; font-size: 12px; color: var(--el-text-color-secondary); }
.test-ok { font-size: 12px; color: var(--el-color-success); }
.test-fail { font-size: 12px; color: var(--el-color-danger); }
.unit { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
