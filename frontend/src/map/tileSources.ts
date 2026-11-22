/** Leaflet 瓦片源定义。内部坐标 GCJ02，显示端按源做坐标变换。 */
import { bd09ToGcj02, gcj02ToBd09, gcj02ToWgs84, wgs84ToGcj02 } from '../utils/coordTransform'

export interface TileSource {
  id: string
  label: string
  /** chinatmsproviders 家族名 */
  family: string
  /** 地图 CRS：百度特殊投影，其余标准墨卡托 */
  crs: 'webmercator' | 'baidu'
  /** GCJ02 → 显示坐标 */
  toDisplay: (lng: number, lat: number) => [number, number]
  /** 显示坐标 → GCJ02 */
  toCanonical: (lng: number, lat: number) => [number, number]
  /** 天地图 tk（tianditu 必需） */
  needsTk?: boolean
  note?: string
}

export const TILE_SOURCES: TileSource[] = [
  {
    id: 'amap',
    label: '高德瓦片',
    family: 'GaoDe',
    crs: 'webmercator',
    toDisplay: (lng, lat) => [lng, lat],
    toCanonical: (lng, lat) => [lng, lat],
    note: '免 SDK 授权，更新稍慢',
  },
  {
    id: 'tencent',
    label: '腾讯瓦片',
    family: 'Tencent',
    crs: 'webmercator',
    toDisplay: (lng, lat) => [lng, lat],
    toCanonical: (lng, lat) => [lng, lat],
    note: '免 SDK 授权，更新稍慢',
  },
  {
    id: 'tianditu',
    label: '天地图（官方免费）',
    family: 'TianDiTu',
    crs: 'webmercator',
    toDisplay: (lng, lat) => gcj02ToWgs84(lng, lat),
    toCanonical: (lng, lat) => wgs84ToGcj02(lng, lat),
    needsTk: true,
    note: '官方接口，需 tk（天地图控制台免费申请）',
  },
  {
    id: 'osm',
    label: 'OSM',
    family: 'OSM',
    crs: 'webmercator',
    toDisplay: (lng, lat) => gcj02ToWgs84(lng, lat),
    toCanonical: (lng, lat) => wgs84ToGcj02(lng, lat),
    note: '境外数据为主，国内细节较粗',
  },
  {
    id: 'baidu',
    label: '百度瓦片',
    family: 'Baidu',
    crs: 'baidu',
    toDisplay: (lng, lat) => gcj02ToBd09(lng, lat),
    toCanonical: (lng, lat) => bd09ToGcj02(lng, lat),
    note: '免 SDK 授权，需 BD09 投影',
  },
]

export function getTileSource(id: string): TileSource {
  return TILE_SOURCES.find((s) => s.id === id) || TILE_SOURCES[0]
}
