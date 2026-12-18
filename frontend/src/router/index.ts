import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: () => import('../views/LoginView.vue'), meta: { public: true } },
    { path: '/', redirect: '/places' },
    { path: '/places', component: () => import('../views/PlacesView.vue') },
    { path: '/reachability', component: () => import('../views/ReachabilityView.vue') },
    { path: '/compare', component: () => import('../views/CompareView.vue') },
    { path: '/insert', component: () => import('../views/InsertView.vue') },
    { path: '/insert-contour', component: () => import('../views/InsertContourView.vue') },
    { path: '/collected', component: () => import('../views/CollectedOrdersView.vue') },
    { path: '/settings', component: () => import('../views/SettingsView.vue') },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (!auth.ready) await auth.init()
  if (!to.meta.public && !auth.user) {
    return { path: '/login', query: to.fullPath !== '/' ? { redirect: to.fullPath } : {} }
  }
  if (to.path === '/login' && auth.user) {
    return { path: '/places' }
  }
})

export default router
