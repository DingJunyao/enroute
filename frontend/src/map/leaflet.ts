/** Leaflet 引擎适配器（默认引擎）：多源瓦片 + 坐标口径转换。 */
import L from 'leaflet'
import 'proj4leaflet'
import 'leaflet.chinatmsproviders'
import type { LngLat, MapAdapter, OverlaySpec } from './adapter'
import { getTileSource, type TileSource } from './tileSources'

// 让 TS 认识这两个无类型包的副作用
declare module 'leaflet' {
  function chinaProvider(type: string, options?: any): L.TileLayer
}

export class LeafletAdapter implements MapAdapter {
  engine = 'leaflet' as const
  private map: L.Map | null = null
  private tileLayers: L.TileLayer[] = []
  private overlays: L.Layer[] = []
  private clickCb: ((pos: LngLat) => void) | null = null
  private moveCb: ((pos: LngLat, pixel: { x: number; y: number }) => void) | null = null
  private outCb: (() => void) | null = null
  private source: TileSource
  private tk = ''
  private lastCenter: LngLat = { lng: 116.397428, lat: 39.90923 }
  private lastZoom = 12

  constructor(sourceId: string, tk = '') {
    this.source = getTileSource(sourceId)
    this.tk = tk
  }

  async init(el: HTMLElement, opts: { center: LngLat; zoom: number }) {
    this.lastCenter = opts.center
    this.lastZoom = opts.zoom
    this.createMap(el, opts)
  }

  private createMap(el: HTMLElement, opts: { center: LngLat; zoom: number }) {
    const shown = this.source.toDisplay(opts.center.lng, opts.center.lat)
    const mapOptions: any = {
      zoom: opts.zoom,
      center: [shown[1], shown[0]] as L.LatLngExpression,
      zoomControl: true,
      attributionControl: false,
      preferCanvas: false,
    }
    if (this.source.crs === 'baidu') {
      mapOptions.crs = (L as any).CRS.Baidu
    }
    this.map = L.map(el, mapOptions)
    this.addTiles()
    this.map.on('click', (e: L.LeafletMouseEvent) => {
      if (!this.clickCb) return
      const c = this.source.toCanonical(e.latlng.lng, e.latlng.lat)
      this.clickCb({ lng: c[0], lat: c[1] })
    })
    this.map.on('mousemove', (e: L.LeafletMouseEvent) => {
      if (!this.moveCb) return
      const c = this.source.toCanonical(e.latlng.lng, e.latlng.lat)
      this.moveCb({ lng: c[0], lat: c[1] }, { x: e.containerPoint.x, y: e.containerPoint.y })
    })
    this.map.on('mouseout', () => this.outCb?.())
    // 容器尺寸变化时校正（视图切换/侧栏宽度变化后避免瓦片残缺）
    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => {
        this.map?.invalidateSize()
      })
      this.resizeObserver.observe(el)
      setTimeout(() => this.map?.invalidateSize(), 150)
    }
  }

  private resizeObserver: ResizeObserver | null = null

  private addTiles() {
    if (!this.map) return
    const opts: any = { maxZoom: 18 }
    if (this.source.id === 'tianditu') {
      if (!this.tk) {
        console.warn('[EnRoute] 天地图需要 tk，已回退高德瓦片；请在设置里填写天地图 tk')
        this.source = getTileSource('amap')
      } else {
        opts.key = this.tk
      }
    }
    this.tileLayers.push((L as any).tileLayer.chinaProvider(`${this.source.family}.Normal.Map`, { ...opts }))
    if (this.source.id === 'tianditu') {
      this.tileLayers.push((L as any).tileLayer.chinaProvider('TianDiTu.Normal.Annotion', { maxZoom: 18, key: this.tk }))
    }
    for (const t of this.tileLayers) t.addTo(this.map)
  }

  destroy() {
    this.resizeObserver?.disconnect()
    this.resizeObserver = null
    if (this.map) {
      this.map.remove()
      this.map = null
    }
    this.tileLayers = []
    this.overlays = []
  }

  setCenter(center: LngLat, zoom?: number) {
    if (!this.map) return
    const shown = this.source.toDisplay(center.lng, center.lat)
    this.lastCenter = center
    if (zoom != null) this.lastZoom = zoom
    this.map.setView([shown[1], shown[0]], zoom ?? this.map.getZoom())
  }

  getCenter(): LngLat {
    if (!this.map) return this.lastCenter
    const c = this.map.getCenter()
    const canon = this.source.toCanonical(c.lng, c.lat)
    return { lng: canon[0], lat: canon[1] }
  }

  getZoom(): number {
    return this.map?.getZoom() ?? this.lastZoom
  }

  fitPoints(points: LngLat[], maxZoom = 14) {
    if (!this.map || points.length === 0) return
    const bounds = L.latLngBounds(points.map((p) => {
      const d = this.source.toDisplay(p.lng, p.lat)
      return [d[1], d[0]] as L.LatLngExpression
    }))
    this.map.fitBounds(bounds, { padding: [40, 40], maxZoom })
  }

  resize() {
    this.map?.invalidateSize()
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
    for (const layer of this.overlays) this.map.removeLayer(layer)
    this.overlays = []
    for (const spec of specs) {
      const layer = this.buildLayer(spec)
      if (layer) {
        layer.addTo(this.map)
        this.overlays.push(layer)
      }
    }
  }

  private buildLayer(spec: OverlaySpec): L.Layer | null {
    const src = this.source
    if (spec.kind === 'marker') {
      const d = src.toDisplay(spec.pos.lng, spec.pos.lat)
      const color = spec.opts?.color || '#409eff'
      const label = spec.opts?.label || ''
      const icon = L.divIcon({
        className: '',
        html: `<div style="position:relative"><div style="width:12px;height:12px;border-radius:50%;background:${color};border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4);position:absolute;left:-6px;top:-6px"></div>${label ? `<div class="marker-chip" style="--mc:${color};position:absolute;left:8px;top:-16px">${label}</div>` : ''}</div>`,
        iconSize: [0, 0],
      })
      const marker = L.marker([d[1], d[0]], { icon, draggable: spec.opts?.draggable || false })
      if (spec.opts?.onClick) {
        marker.on('click', () => spec.opts!.onClick!({ lng: spec.pos.lng, lat: spec.pos.lat }))
      }
      return marker
    }
    if (spec.kind === 'label') {
      const d = src.toDisplay(spec.pos.lng, spec.pos.lat)
      const color = spec.opts?.color || '#409eff'
      const text = spec.opts?.text || ''
      const icon = L.divIcon({
        className: '',
        html: `<div class="contour-label" style="--cl:${color}">${text}</div>`,
        iconSize: [0, 0],
      })
      return L.marker([d[1], d[0]], { icon, interactive: false })
    }
    if (spec.kind === 'polyline') {
      const pts = spec.points.map((p) => {
        const d = src.toDisplay(p.lng, p.lat)
        return [d[1], d[0]] as L.LatLngExpression
      })
      return L.polyline(pts, {
        color: spec.opts?.color || '#409eff',
        weight: spec.opts?.weight ?? 4,
        opacity: spec.opts?.opacity ?? 0.9,
        dashArray: spec.opts?.dashArray ?? undefined,
      })
    }
    // polygon：首环为外环，其余为内环（挖空）
    const toLatLngs = (ring: LngLat[]) =>
      ring.map((p) => {
        const d = src.toDisplay(p.lng, p.lat)
        return [d[1], d[0]] as L.LatLngExpression
      })
    const rings = [spec.points, ...(spec.holes ?? [])].map(toLatLngs)
    return L.polygon(rings, {
      color: spec.opts?.color || '#409eff',
      fillColor: spec.opts?.fillColor || '#409eff',
      fillOpacity: spec.opts?.fillOpacity ?? 0.2,
      weight: spec.opts?.weight ?? 1,
      opacity: spec.opts?.opacity ?? 0.9,
    })
  }
}
