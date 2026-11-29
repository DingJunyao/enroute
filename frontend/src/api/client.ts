import axios from 'axios'

export const TOKEN_KEY = 'enroute.auth.token'

export const getToken = () => localStorage.getItem(TOKEN_KEY)
export const setToken = (token: string) => localStorage.setItem(TOKEN_KEY, token)
export const clearToken = () => localStorage.removeItem(TOKEN_KEY)

export const client = axios.create({ baseURL: '/api', timeout: 120000 })

client.interceptors.request.use((config) => {
  const token = getToken()
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

client.interceptors.response.use(
  (resp) => resp,
  (err) => {
    // 登录失效：清 token 回登录页（登录/注册接口本身的 401 是密码错误，不跳转）
    if (err?.response?.status === 401 && !String(err.config?.url || '').startsWith('/auth/')) {
      clearToken()
      if (!window.location.pathname.startsWith('/login')) {
        window.location.assign('/login?expired=1')
      }
    }
    const detail = err?.response?.data?.detail || err.message || '请求失败'
    return Promise.reject(new Error(typeof detail === 'string' ? detail : JSON.stringify(detail)))
  },
)
