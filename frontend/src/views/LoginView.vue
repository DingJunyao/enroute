<script setup lang="ts">
/** 登录/注册页：首个注册账号自动成为管理员。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { fetchRegisterInfo } from '../api'
import type { RegisterInfo } from '../types'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const tab = ref<'login' | 'register'>('login')
const info = ref<RegisterInfo | null>(null)
const loading = ref(false)
const expired = route.query.expired === '1'

const registerAvailable = computed(() => {
  if (!info.value) return true // 信息未到时先显示，提交前再校验
  return info.value.mode !== 'closed'
})

const loginForm = reactive({ username: '', password: '' })
const regForm = reactive({ username: '', password: '', confirm: '', invite_code: '' })
const loginRef = ref()
const regRef = ref()

const loginRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}
const regRules = computed(() => ({
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { min: 2, max: 24, message: '2~24 个字符，不能含空格', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 6, message: '密码至少 6 位', trigger: 'blur' },
  ],
  confirm: [
    {
      validator: (_: unknown, value: string, cb: (err?: Error) => void) => {
        if (value !== regForm.password) cb(new Error('两次输入的密码不一致'))
        else cb()
      },
      trigger: 'blur',
    },
  ],
  invite_code: info.value?.mode === 'invite'
    ? [{ required: true, message: '请输入邀请码', trigger: 'blur' }]
    : [],
}))

onMounted(async () => {
  try {
    info.value = await fetchRegisterInfo()
    if (info.value.mode === 'closed') tab.value = 'login'
  } catch {
    // 后端未起或网络问题：登录页仍可用，提交时会报错
  }
})

async function validateForm(form: typeof loginRef.value | typeof regRef.value): Promise<boolean> {
  return form?.validate().then(() => true).catch(() => false) ?? false
}

async function doLogin() {
  if (!(await validateForm(loginRef.value))) return
  loading.value = true
  try {
    await auth.login(loginForm.username.trim(), loginForm.password)
    goNext()
  } catch (err: any) {
    ElMessage.error(err.message || '登录失败')
  } finally {
    loading.value = false
  }
}

async function doRegister() {
  if (info.value?.mode === 'closed') {
    ElMessage.error('注册已关闭，请联系管理员')
    return
  }
  if (!(await validateForm(regRef.value))) return
  loading.value = true
  try {
    await auth.register(regForm.username.trim(), regForm.password, regForm.invite_code || undefined)
    ElMessage.success(auth.user?.is_admin ? '注册成功，本账号为管理员' : '注册成功')
    goNext()
  } catch (err: any) {
    ElMessage.error(err.message || '注册失败')
  } finally {
    loading.value = false
  }
}

function goNext() {
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/places'
  router.replace(redirect.startsWith('/') ? redirect : '/places')
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <div class="login-brand">
        <span class="login-logo">🧭</span>
        <div>
          <div class="login-title">顺路罗盘</div>
          <div class="login-sub">EnRoute · 顺风车接单决策助手</div>
        </div>
      </div>

      <el-alert v-if="expired" type="warning" :closable="false" show-icon title="登录已过期，请重新登录" style="margin-bottom: 12px" />

      <el-alert
        v-if="info && !info.has_users"
        type="info"
        :closable="false"
        show-icon
        title="首次使用：注册的第一个账号将成为管理员"
        style="margin-bottom: 12px"
      />
      <el-alert
        v-if="info && info.has_users && info.mode === 'closed'"
        type="warning"
        :closable="false"
        show-icon
        title="注册已关闭，请联系管理员开通或索要邀请码"
        style="margin-bottom: 12px"
      />

      <el-tabs v-model="tab" :stretch="true">
        <el-tab-pane label="登录" name="login">
          <el-form ref="loginRef" :model="loginForm" :rules="loginRules" label-position="top" @keyup.enter="doLogin">
            <el-form-item label="用户名" prop="username">
              <el-input v-model="loginForm.username" placeholder="用户名" autofocus />
            </el-form-item>
            <el-form-item label="密码" prop="password">
              <el-input v-model="loginForm.password" type="password" placeholder="密码" show-password />
            </el-form-item>
            <el-button type="primary" style="width: 100%" :loading="loading" @click="doLogin">登录</el-button>
          </el-form>
        </el-tab-pane>

        <el-tab-pane v-if="registerAvailable" label="注册" name="register">
          <el-form ref="regRef" :model="regForm" :rules="regRules" label-position="top" @keyup.enter="doRegister">
            <el-form-item label="用户名" prop="username">
              <el-input v-model="regForm.username" placeholder="2~24 个字符" />
            </el-form-item>
            <el-form-item label="密码" prop="password">
              <el-input v-model="regForm.password" type="password" placeholder="至少 6 位" show-password />
            </el-form-item>
            <el-form-item label="确认密码" prop="confirm">
              <el-input v-model="regForm.confirm" type="password" placeholder="再输一遍" show-password />
            </el-form-item>
            <el-form-item v-if="info?.mode === 'invite'" label="邀请码" prop="invite_code">
              <el-input v-model="regForm.invite_code" placeholder="形如 A3F9-C21B，向管理员索取" />
            </el-form-item>
            <el-button type="primary" style="width: 100%" :loading="loading" @click="doRegister">注册</el-button>
          </el-form>
        </el-tab-pane>
      </el-tabs>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  height: 100vh;
  height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(160deg, #eef4fb 0%, #f7f9fc 60%, #eef7f2 100%);
  padding: 16px;
}
.login-card {
  width: 360px;
  max-width: 100%;
  background: #fff;
  border-radius: 12px;
  box-shadow: 0 8px 30px rgba(31, 56, 88, 0.1);
  padding: 24px 26px 18px;
}
.login-brand { display: flex; align-items: center; gap: 12px; margin-bottom: 18px; }
.login-logo { font-size: 34px; }
.login-title { font-size: 18px; font-weight: 700; color: #1f3858; }
.login-sub { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
</style>
