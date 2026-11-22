/** 地图适配器工厂。engine：leaflet（默认）| amap（可选，需 JSAPI key）。 */
import { LeafletAdapter } from './leaflet'
import { AMapAdapter } from './amap'
import type { MapAdapter } from './adapter'

export * from './adapter'
export { TILE_SOURCES, getTileSource, type TileSource } from './tileSources'
export { loadAMap } from './amap'

export interface CreateAdapterOpts {
  engine: 'leaflet' | 'amap'
  tileSource: string
  tiandituTk: string
  amapJsapiKey?: string
  amapSecurity?: string
}

export function createAdapter(opts: CreateAdapterOpts): MapAdapter {
  if (opts.engine === 'amap' && opts.amapJsapiKey) {
    return new AMapAdapter(opts.amapJsapiKey, opts.amapSecurity)
  }
  return new LeafletAdapter(opts.tileSource, opts.tiandituTk)
}
