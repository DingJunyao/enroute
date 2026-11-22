import { createRouter, createWebHistory } from 'vue-router'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/places' },
    { path: '/places', component: () => import('../views/PlacesView.vue') },
    { path: '/reachability', component: () => import('../views/ReachabilityView.vue') },
    { path: '/compare', component: () => import('../views/CompareView.vue') },
    { path: '/insert', component: () => import('../views/InsertView.vue') },
    { path: '/settings', component: () => import('../views/SettingsView.vue') },
  ],
})

export default router
