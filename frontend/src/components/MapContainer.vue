<script setup lang="ts">
/** 地图容器：封装引擎切换（Leaflet 默认 / AMap JSAPI 可选）、覆盖物注册表、点击事件。 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Close, FullScreen } from '@element-plus/icons-vue'
import { useConfigStore } from '../stores/config'
import { createAdapter, type MapAdapter, type OverlaySpec } from '../map'
import { dispatchPick } from '../map/pickManager'
import MapToolbar from './MapToolbar.vue'

const config = useConfigStore()
const mapEl = ref<HTMLElement | null>(null)
const ready = ref(false)
/** 移动端全屏查看地图（CSS 固定定位，不用 Fullscreen API，iOS 也可用） */
const expanded = ref(false)

let adapter: MapAdapter | null = null
const registries = new Map<string, OverlaySpec[]>()
const clickHandlers: Array<(pos: { lng: number; lat: number }) => void> = []
const moveHandlers: Array<(pos: { lng: number; lat: number }, pixel: { x: number; y: number }) => void> = []
const outHandlers: Array<() => void> = []
let savedCenter: { lng: number; lat: number } | null = null
let savedZoom: number | null = null

function effectiveEngine(): 'leaflet' | 'amap' {
  if (config.defaults.display_engine === 'amap' && config.providerViews.amap?.jsapi_ready) {
    return 'amap'
  }
  return 'leaflet'
}

async function build() {
  const el = mapEl.value
  if (!el) return
  adapter?.destroy()
  adapter = null
  ready.value = false
  // 清空容器内残留 DOM（Leaflet remove 后仍可能留下节点）
  while (el.firstChild) el.removeChild(el.firstChild)

  const engine = effectiveEngine()
  try {
    adapter = createAdapter({
      engine,
      tileSource: config.defaults.tile_source,
      tiandituTk: config.defaults.tianditu_tk,
      amapJsapiKey: config.providerViews.amap?.jsapi_key,
      amapSecurity: config.providerViews.amap?.jsapi_security,
    })
    const center = savedCenter || { lng: 116.397428, lat: 39.90923 }
    const zoom = savedZoom ?? 12
    await adapter.init(el, { center, zoom })
    adapter.onClick((pos) => {
      clickHandlers.forEach((cb) => cb(pos))
      dispatchPick(pos.lng, pos.lat)
    })
    adapter.onMouseMove((pos, pixel) => moveHandlers.forEach((cb) => cb(pos, pixel)))
    adapter.onMouseOut(() => outHandlers.forEach((cb) => cb()))
    adapter.renderAll([...registries.values()].flat())
    ready.value = true
  } catch (err: any) {
    ElMessage.error(`地图初始化失败：${err?.message || err}`)
    if (engine === 'amap') {
      // JSAPI 失败自动回退 Leaflet
      config.saveConfig({ defaults: { ...config.defaults, display_engine: 'leaflet' } })
    }
  }
}

onMounted(async () => {
  if (!config.loaded) await config.fetch()
  window.addEventListener('keydown', onKeydown)
  watch(
    () => [effectiveEngine(), config.defaults.tile_source, config.defaults.tianditu_tk],
    () => {
      // 保存当前视角
      if (adapter && ready.value) {
        try {
          savedCenter = adapter.getCenter()
          savedZoom = adapter.getZoom()
        } catch { /* 地图异常时忽略 */ }
      }
      build()
    },
    { immediate: true },
  )
})

onBeforeUnmount(() => {
  adapter?.destroy()
  document.body.style.overflow = ''
  window.removeEventListener('keydown', onKeydown)
})

/** 展开/收起全屏地图：布局变化后让引擎重新计算视口 */
function toggleExpand() {
  expanded.value = !expanded.value
  document.body.style.overflow = expanded.value ? 'hidden' : ''
  // CSS 过渡结束后校正尺寸（Leaflet 有 ResizeObserver 兜底，AMap 需显式 resize）
  setTimeout(() => adapter?.resize(), 80)
  setTimeout(() => adapter?.resize(), 320)
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && expanded.value) toggleExpand()
}

function render() {
  adapter?.renderAll([...registries.values()].flat())
}

function setOverlays(group: string, specs: OverlaySpec[]) {
  registries.set(group, specs)
  render()
}

function clearGroup(group: string) {
  registries.delete(group)
  render()
}

function setCenter(p: { lng: number; lat: number }, zoom?: number) {
  savedCenter = p
  if (zoom != null) savedZoom = zoom
  adapter?.setCenter(p, zoom)
}

function fitPoints(points: Array<{ lng: number; lat: number }>, maxZoom?: number) {
  adapter?.fitPoints(points, maxZoom)
}

function getCenter() {
  return adapter?.getCenter() || { lng: 116.397428, lat: 39.90923 }
}

function onClick(cb: (pos: { lng: number; lat: number }) => void) {
  clickHandlers.push(cb)
  return () => {
    const i = clickHandlers.indexOf(cb)
    if (i >= 0) clickHandlers.splice(i, 1)
  }
}

function onMouseMove(cb: (pos: { lng: number; lat: number }, pixel: { x: number; y: number }) => void) {
  moveHandlers.push(cb)
  return () => {
    const i = moveHandlers.indexOf(cb)
    if (i >= 0) moveHandlers.splice(i, 1)
  }
}

function onMouseOut(cb: () => void) {
  outHandlers.push(cb)
  return () => {
    const i = outHandlers.indexOf(cb)
    if (i >= 0) outHandlers.splice(i, 1)
  }
}

defineExpose({ setOverlays, clearGroup, setCenter, fitPoints, onClick, onMouseMove, onMouseOut, getCenter })
</script>

<template>
  <div class="view-map" :class="{ 'map-expanded': expanded }">
    <div ref="mapEl" class="map-box"></div>
    <MapToolbar v-if="ready" />
    <button
      v-if="ready"
      type="button"
      class="map-expand-btn"
      :aria-label="expanded ? '退出全屏' : '全屏查看地图'"
      :title="expanded ? '退出全屏' : '全屏查看地图'"
      @click="toggleExpand"
    >
      <el-icon><Close v-if="expanded" /><FullScreen v-else /></el-icon>
    </button>
    <slot></slot>
  </div>
</template>
