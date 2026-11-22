/** AMap JSAPI 2.0 引擎适配器（可选引擎，需要 jsapi_key）。 */
import type { LngLat, MapAdapter, OverlaySpec } from './adapter'

let amapLoading: Promise<any> | null = null

export function loadAMap(key: string, securityJsCode?: string): Promise<any> {
  const w = window as any
  if (w.AMap) return Promise.resolve(w.AMap)
  if (amapLoading) return amapLoading
  if (securityJsCode) {
    w._AMapSecurityConfig = { securityJsCode }
  }
  amapLoading = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${key}`
    script.onload = () => resolve((window as any).AMap)
    script.onerror = () => {
      amapLoading = null
      reject(new Error('高德 JSAPI 脚本加载失败，请检查网络与 key 配置'))
    }
    document.head.appendChild(script)
  })
  return amapLoading
}

export class AMapAdapter implements MapAdapter {
  engine = 'amap' as const
  private AMap: any = null
  private map: any = null
  private overlays: any[] = []
  private clickCb: ((pos: LngLat) => void) | null = null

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

  onClick(cb: (pos: LngLat) => void) {
    this.clickCb = cb
  }

  renderAll(specs: OverlaySpec[]) {
    if (!this.map) return
    this.map.remove(this.overlays)
    this.overlays = []
    const AMap = this.AMap
    for (const spec of specs) {
      try {
        if (spec.kind === 'marker') {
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
          const poly = new AMap.Polygon({
            path: spec.points.map((p) => [p.lng, p.lat]),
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
