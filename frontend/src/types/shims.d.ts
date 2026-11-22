/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<{}, {}, any>
  export default component
}

// 无类型声明的地图侧挂包（副作用导入）
declare module 'leaflet.chinatmsproviders'
declare module 'proj4leaflet'
