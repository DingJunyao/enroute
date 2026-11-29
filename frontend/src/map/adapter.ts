/** 地图适配器统一接口。所有坐标进出均为 GCJ02（显示端由各引擎自行转换）。 */
import type { LngLat } from '../types'

export type { LngLat } from '../types'

export interface MarkerOpts {
  label?: string
  color?: string
  draggable?: boolean
  onClick?: (pos: LngLat) => void
}

export interface PolyOpts {
  color?: string
  weight?: number
  opacity?: number
  dashArray?: string | null
}

export interface PolygonOpts {
  color?: string
  fillColor?: string
  fillOpacity?: number
  weight?: number
  opacity?: number
}

export interface LabelOpts {
  text?: string
  color?: string
}

export type OverlaySpec =
  | { kind: 'marker'; group: string; id: string; pos: LngLat; opts?: MarkerOpts }
  | { kind: 'label'; group: string; id: string; pos: LngLat; opts?: LabelOpts }
  | { kind: 'polyline'; group: string; id: string; points: LngLat[]; opts?: PolyOpts }
  /** holes：内环（挖空），用于绘制等值线的色带，避免同心多边形填充叠加 */
  | { kind: 'polygon'; group: string; id: string; points: LngLat[]; holes?: LngLat[][]; opts?: PolygonOpts }

export interface MapAdapter {
  engine: 'leaflet' | 'amap'
  init(el: HTMLElement, opts: { center: LngLat; zoom: number }): Promise<void>
  destroy(): void
  setCenter(center: LngLat, zoom?: number): void
  getCenter(): LngLat
  getZoom(): number
  fitPoints(points: LngLat[], maxZoom?: number): void
  /** 容器尺寸变化后让引擎重新计算视口（如进入/退出全屏） */
  resize(): void
  /** 全量渲染（覆盖式） */
  renderAll(specs: OverlaySpec[]): void
  onClick(cb: (pos: LngLat) => void): void
  /** 鼠标移动：坐标 + 容器内像素位置（用于悬停读数） */
  onMouseMove(cb: (pos: LngLat, pixel: { x: number; y: number }) => void): void
  onMouseOut(cb: () => void): void
}
