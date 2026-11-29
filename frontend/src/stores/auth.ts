import { defineStore } from 'pinia'
import { fetchMe, loginApi, logoutApi, registerApi } from '../api'
import { clearToken, getToken, setToken } from '../api/client'
import type { AuthUser } from '../types'

/** 登录态：token 存 localStorage（enroute.auth.token），用户信息在会话内。 */
export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: null as AuthUser | null,
    ready: false, // 是否已完成过一次登录态校验（/auth/me）
  }),
  getters: {
    isAdmin: (state) => state.user?.is_admin ?? false,
  },
  actions: {
    async init() {
      if (this.ready) return
      if (getToken()) {
        try {
          this.user = await fetchMe()
        } catch {
          // 401 时 client 拦截器已清 token 并跳登录页
          clearToken()
          this.user = null
        }
      }
      this.ready = true
    },
    async login(username: string, password: string) {
      const payload = await loginApi(username, password)
      setToken(payload.token)
      this.user = payload.user
    },
    async register(username: string, password: string, invite_code?: string) {
      const payload = await registerApi(username, password, invite_code)
      setToken(payload.token)
      this.user = payload.user
    },
    async logout() {
      try {
        await logoutApi()
      } catch {
        // 会话可能已失效，本地照常清理
      }
      clearToken()
      this.user = null
      window.location.assign('/login')
    },
  },
})
