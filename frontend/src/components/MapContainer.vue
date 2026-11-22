<script setup lang="ts">
/** 地图容器：封装引擎切换（Leaflet 默认 / AMap JSAPI 可选）、覆盖物注册表、点击事件。 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useConfigStore } from '../stores/config'
import { createAdapter, type MapAdapter, type OverlaySpec } from '../map'
import { dispatchPick } from '../map/pickManager'
import MapToolbar from './MapToolbar.vue'

const config = useConfigStore()
const mapEl = ref<HTMLElement | null>(null)
const ready = ref(false)

let adapter: MapAdapter | null = null
const registries = new Map<string, OverlaySpec[]>()
const clickHandlers: Array<(pos: { lng: number; lat: number }) => void> = []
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

onBeforeUnmount(() => adapter?.destroy())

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

defineExpose({ setOverlays, clearGroup, setCenter, fitPoints, onClick, getCenter })
</script>

<template>
  <div class="view-map">
    <div ref="mapEl" class="map-box"></div>
    <MapToolbar v-if="ready" />
    <slot></slot>
  </div>
</template>
