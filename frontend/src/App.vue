<script setup lang="ts">
import { onMounted, watch } from 'vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { Aim, DataLine, Grid, Location, MapLocation, Plus, Setting } from '@element-plus/icons-vue'
import { SwitchButton } from '@element-plus/icons-vue'
import { useAuthStore } from './stores/auth'
import { useConfigStore } from './stores/config'
import ProviderBadge from './components/ProviderBadge.vue'

const auth = useAuthStore()
const config = useConfigStore()

onMounted(() => auth.init())
// 登录后才有各自的配置（成本/时段设置为每用户）
watch(() => auth.user?.id, (id) => { if (id) config.fetch() })
</script>

<template>
  <el-config-provider :locale="zhCn">
    <!-- 未登录只渲染全屏登录页；登录后是带顶栏的应用骨架 -->
    <router-view v-if="!auth.user" />
    <el-container v-else class="app-shell">
    <el-header class="app-header" height="56px">
      <div class="brand">
        <span>🧭</span>
        <span>顺路罗盘 <small>EnRoute</small></span>
      </div>
      <el-menu mode="horizontal" router :default-active="$route.path" class="nav" :ellipsis="false">
        <el-menu-item index="/places">
          <el-icon class="nav-icon"><Location /></el-icon>
          <span class="nav-label">地点</span>
        </el-menu-item>
        <el-menu-item index="/reachability">
          <el-icon class="nav-icon"><Aim /></el-icon>
          <span class="nav-label"><span class="nav-long">可达性</span><span class="nav-short">可达</span></span>
        </el-menu-item>
        <el-menu-item index="/compare">
          <el-icon class="nav-icon"><DataLine /></el-icon>
          <span class="nav-label"><span class="nav-long">订单对比</span><span class="nav-short">对比</span></span>
        </el-menu-item>
        <el-menu-item index="/insert">
          <el-icon class="nav-icon"><Plus /></el-icon>
          <span class="nav-label"><span class="nav-long">插入行程</span><span class="nav-short">插入</span></span>
        </el-menu-item>
        <el-menu-item index="/collected">
          <el-icon class="nav-icon"><MapLocation /></el-icon>
          <span class="nav-label"><span class="nav-long">订单地图</span><span class="nav-short">地图</span></span>
        </el-menu-item>
        <el-menu-item index="/insert-contour">
          <el-icon class="nav-icon"><Grid /></el-icon>
          <span class="nav-label"><span class="nav-long">插入等高线</span><span class="nav-short">等高线</span></span>
        </el-menu-item>
        <el-menu-item index="/settings">
          <el-icon class="nav-icon"><Setting /></el-icon>
          <span class="nav-label">设置</span>
        </el-menu-item>
      </el-menu>
      <div class="header-right">
        <ProviderBadge />
        <div class="user-chip">
          <el-tag v-if="auth.user?.is_admin" size="small" type="danger" effect="plain">管理员</el-tag>
          <span class="user-name">{{ auth.user?.username }}</span>
          <el-button link size="small" title="退出登录" @click="auth.logout()">
            <el-icon><SwitchButton /></el-icon>
          </el-button>
        </div>
      </div>
    </el-header>
    <el-main class="app-main">
      <router-view />
    </el-main>
    </el-container>
  </el-config-provider>
</template>
