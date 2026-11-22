<script setup lang="ts">
import { onMounted } from 'vue'
import { useConfigStore } from './stores/config'
import ProviderBadge from './components/ProviderBadge.vue'

const config = useConfigStore()
onMounted(() => config.fetch())
</script>

<template>
  <el-container class="app-shell">
    <el-header class="app-header" height="56px">
      <div class="brand">
        <span>🧭</span>
        <span>顺路罗盘 <small>EnRoute</small></span>
      </div>
      <el-menu mode="horizontal" router :default-active="$route.path" class="nav" :ellipsis="false">
        <el-menu-item index="/places">地点</el-menu-item>
        <el-menu-item index="/reachability">可达性</el-menu-item>
        <el-menu-item index="/compare">订单对比</el-menu-item>
        <el-menu-item index="/insert">插入行程</el-menu-item>
        <el-menu-item index="/settings">设置</el-menu-item>
      </el-menu>
      <ProviderBadge />
    </el-header>
    <el-main class="app-main">
      <router-view />
    </el-main>
  </el-container>
</template>
