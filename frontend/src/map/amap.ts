/** AMap JSAPI 2.0 引擎适配器（可选引擎，需要 jsapi_key）。 */
import type { LngLat, MapAdapter, OverlaySpec } from './adapter'

let amapLoading: Promise<any> | null = null

/** 无效 key（类型不是「Web端(JS API)」/ 域名白名单不匹配 / key 错误）时，高德返回只打印日志的 200 空壳脚本，AMap 不会定义 */
const AMAP_KEY_HINT =
  '高德未下发 JSAPI（AMap 未定义）：请检查 JSAPI Key 是否为「Web端(JS API)」类型（而非 Web服务 key）、域名白名单是否包含当前访问地址（局域网 IP 访问需加入白名单或留空）'

export function loadAMap(key: string, securityJsCode?: string): Promise<any> {
  const w = window as any
  if (w.AMap) return Promise.resolve(w.AMap)
  if (amapLoading) return amapLoading
  if (key.includes('•')) {
    // 后端对 jsapi 字段做了掩码（旧版后端）时会发生，掩码串当 key 必被高德拒绝
    return Promise.reject(new Error('收到的 JSAPI Key 是掩码串：请刷新页面重新拉取配置，或更新后端'))
  }
  if (securityJsCode) {
    w._AMapSecurityConfig = { securityJsCode }
  }
  amapLoading = new Promise((resolve, reject) => {
    // appendChild 属官方「异步加载」，须用 &callback= 等待 AMap 完整生成（脚本解析可能晚于 onload）
    const cbName = '__enroute_amap_ready'
    let settled = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const finish = (fail: string | null) => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      delete w[cbName]
      amapLoading = null
      if (fail) reject(new Error(fail))
      else resolve(w.AMap)
    }
    w[cbName] = () => finish(w.AMap ? null : AMAP_KEY_HINT)
    const script = document.createElement('script')
    script.charset = 'utf-8'
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key.trim())}&callback=${cbName}`
    script.onload = () => {
      // 无效 key 的空壳脚本只触发 onload（此处 AMap 未定义）；有效 key 时若 AMap 已同步定义则提前 resolve，
      // 否则继续等 callback。两者都不出现则由下方超时兜底
      if (!settled && w.AMap) finish(null)
    }
    script.onerror = () => finish('高德 JSAPI 脚本加载失败，请检查网络与 key 配置')
    document.head.appendChild(script)
    timer = setTimeout(() => finish(AMAP_KEY_HINT), 10000)
  })
  return amapLoading
}

export class AMapAdapter implements MapAdapter {
  engine = 'amap' as const
  private AMap: any = null
  private map: any = null
  private overlays: any[] = []
  private clickCb: ((pos: LngLat) => void) | null = null
  private moveCb: ((pos: LngLat, pixel: { x: number; y: number }) => void) | null = null
  private outCb: (() => void) | null = null

  constructor(
    private jsapiKey: string,
    private securityJsCode: string | undefined,
  ) {}

  async init(el: HTMLElement, opts: { center: LngLat; zoom: number }) {
    this.AMap = await loadAMap(this.jsapiKey, this.securityJsCode)
    this.map = new this.AMap.Map(el, {
      zoom: opts.zoom,
      center: [opts.center.lng, opts.center.lat],
      viewMode: '2D',
      mapStyle: 'amap://styles/normal',
    })
    this.map.on('click', (e: any) => {
      if (!this.clickCb) return
      const ll = e.lnglat
      this.clickCb({ lng: ll.getLng(), lat: ll.getLat() })
    })
    this.map.on('mousemove', (e: any) => {
      if (!this.moveCb) return
      const ll = e.lnglat
      this.moveCb({ lng: ll.getLng(), lat: ll.getLat() }, { x: e.pixel.x, y: e.pixel.y })
    })
    this.map.on('mouseout', () => this.outCb?.())
  }

  destroy() {
    if (this.map) {
      this.map.destroy()
      this.map = null
    }
    this.overlays = []
  }

  setCenter(center: LngLat, zoom?: number) {
    if (!this.map) return
    if (zoom != null) this.map.setZoomAndCenter(zoom, [center.lng, center.lat])
    else this.map.setCenter([center.lng, center.lat])
  }

  getCenter(): LngLat {
    if (!this.map) return { lng: 116.397428, lat: 39.90923 }
    const c = this.map.getCenter()
    return { lng: c.getLng(), lat: c.getLat() }
  }

  getZoom(): number {
    return this.map?.getZoom() ?? 12
  }

  fitPoints(points: LngLat[], _maxZoom = 14) {
    if (!this.map || points.length === 0) return
    const lats = points.map((p) => p.lat)
    const lngs = points.map((p) => p.lng)
    const bounds = new this.AMap.Bounds(
      [Math.min(...lngs), Math.min(...lats)],
      [Math.max(...lngs), Math.max(...lats)],
    )
    this.map.setBounds(bounds, undefined, undefined, [40, 40, 40, 40])
  }

  resize() {
    this.map?.resize?.()
  }

  onClick(cb: (pos: LngLat) => void) {
    this.clickCb = cb
  }

  onMouseMove(cb: (pos: LngLat, pixel: { x: number; y: number }) => void) {
    this.moveCb = cb
  }

  onMouseOut(cb: () => void) {
    this.outCb = cb
  }

  renderAll(specs: OverlaySpec[]) {
    if (!this.map) return
    this.map.remove(this.overlays)
    this.overlays = []
    const AMap = this.AMap
    for (const spec of specs) {
      try {
        if (spec.kind === 'label') {
          const color = spec.opts?.color || '#409eff'
          const content = document.createElement('div')
          content.className = 'contour-label'
          content.style.setProperty('--cl', color)
          content.textContent = spec.opts?.text || ''
          const label = new AMap.Marker({
            position: [spec.pos.lng, spec.pos.lat],
            content,
            offset: new AMap.Pixel(0, 0),
            zIndex: 200,
          })
          this.map.add(label)
          this.overlays.push(label)
        } else if (spec.kind === 'marker') {
          const color = spec.opts?.color || '#409eff'
          const label = spec.opts?.label || ''
          const content = document.createElement('div')
          content.style.cssText = 'position:relative'
          content.innerHTML =
            `<div style="width:12px;height:12px;border-radius:50%;background:${color};border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4);position:absolute;left:-6px;top:-6px"></div>` +
            (label ? `<div class="marker-chip" style="--mc:${color};position:absolute;left:8px;top:-16px">${label}</div>` : '')
          const marker = new AMap.Marker({
            position: [spec.pos.lng, spec.pos.lat],
            content,
            draggable: spec.opts?.draggable || false,
            offset: new AMap.Pixel(0, 0),
          })
          if (spec.opts?.onClick) {
            marker.on('click', () => spec.opts!.onClick!({ lng: spec.pos.lng, lat: spec.pos.lat }))
          }
          this.map.add(marker)
          this.overlays.push(marker)
        } else if (spec.kind === 'polyline') {
          const line = new AMap.Polyline({
            path: spec.points.map((p) => [p.lng, p.lat]),
            strokeColor: spec.opts?.color || '#409eff',
            strokeWeight: spec.opts?.weight ?? 4,
            strokeOpacity: spec.opts?.opacity ?? 0.9,
            strokeStyle: spec.opts?.dashArray ? 'dashed' : 'solid',
            showInterval: false,
          })
          this.map.add(line)
          this.overlays.push(line)
        } else {
          // AMap 支持多环 path：首环为外环，其余为洞
          const rings = [spec.points, ...(spec.holes ?? [])].map((ring) =>
            ring.map((p) => [p.lng, p.lat] as [number, number]),
          )
          const poly = new AMap.Polygon({
            path: rings.length > 1 ? rings : rings[0],
            strokeColor: spec.opts?.color || '#409eff',
            strokeWeight: spec.opts?.weight ?? 1,
            strokeOpacity: spec.opts?.opacity ?? 0.9,
            fillColor: spec.opts?.fillColor || '#409eff',
            fillOpacity: spec.opts?.fillOpacity ?? 0.2,
          })
          this.map.add(poly)
          this.overlays.push(poly)
        }
      } catch (err) {
        console.warn('[EnRoute] overlay 渲染失败', spec, err)
      }
    }
  }
}
