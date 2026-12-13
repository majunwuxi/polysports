<script setup lang="ts">
import { onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { COMBO_DRAFT_EVENT, readComboDraftCount } from '../utils/comboDraft'

defineProps<{ open: boolean }>()
const emit = defineEmits<{ toggle: [] }>()

const route = useRoute()
const comboCount = ref(0)

function syncComboCount() {
  comboCount.value = readComboDraftCount()
}

onMounted(() => {
  syncComboCount()
  window.addEventListener('storage', syncComboCount)
  window.addEventListener(COMBO_DRAFT_EVENT, syncComboCount)
})
onUnmounted(() => {
  window.removeEventListener('storage', syncComboCount)
  window.removeEventListener(COMBO_DRAFT_EVENT, syncComboCount)
})
onActivated(syncComboCount)
watch(() => route.fullPath, syncComboCount)
</script>

<template>
  <header class="mobile-header">
    <div class="brand"><span class="brand-mark">P</span> PolySports</div>
    <button class="menu-button" :aria-expanded="open" aria-controls="primary-nav" @click="emit('toggle')">菜单</button>
  </header>
  <aside id="primary-nav" class="sidebar" :class="{ open }">
    <div class="brand sidebar-brand"><span class="brand-mark">P</span> PolySports</div>
    <nav class="sidebar-nav" aria-label="主导航">
      <div class="nav-group" role="group" aria-label="工作台">
        <p class="nav-label">工作台</p>
        <RouterLink to="/">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <rect x="2" y="2" width="5" height="5" rx="1" />
              <rect x="9" y="2" width="5" height="5" rx="1" />
              <rect x="2" y="9" width="5" height="5" rx="1" />
              <rect x="9" y="9" width="5" height="5" rx="1" />
            </svg>
            总览
          </span>
        </RouterLink>
      </div>

      <div class="nav-group" role="group" aria-label="赛事与下单">
        <p class="nav-group-label">赛事与下单</p>
        <RouterLink to="/sports/football">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <circle cx="8" cy="8" r="6" />
              <polygon points="8,4.6 10.7,6.6 9.7,9.8 6.3,9.8 5.3,6.6" />
            </svg>
            足球赛事
          </span>
        </RouterLink>
        <RouterLink to="/sports/nba">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <circle cx="8" cy="8" r="6" />
              <path d="M2.2 8h11.6M8 2.2v11.6" />
            </svg>
            NBA 赛事
          </span>
        </RouterLink>
        <RouterLink to="/quick-combo">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <path d="M9 1.5L3.5 9H8l-1 5.5L12.5 7H8z" stroke-linejoin="round" />
            </svg>
            快速组合
          </span>
        </RouterLink>
        <RouterLink to="/combos">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <path d="M2.5 5L8 2l5.5 3L8 8 2.5 5z" stroke-linejoin="round" />
              <path d="M2.5 8.5L8 11.5l5.5-3M2.5 11.5L8 14.5l5.5-3" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            组合交易
          </span>
          <span v-if="comboCount > 0" class="nav-badge" :aria-label="`已选 ${comboCount} 腿`">{{ comboCount }}</span>
        </RouterLink>
      </div>

      <div class="nav-group" role="group" aria-label="账本与复盘">
        <p class="nav-group-label">账本与复盘</p>
        <RouterLink to="/orders">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <rect x="3" y="2.5" width="10" height="11" rx="1.5" />
              <path d="M5.5 6h5M5.5 8.5h5M5.5 11h3" stroke-linecap="round" />
            </svg>
            交易记录
          </span>
        </RouterLink>
        <RouterLink to="/pnl-calendar">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <rect x="2.5" y="3.5" width="11" height="10" rx="1.5" />
              <path d="M5.5 2v2.5M10.5 2v2.5M2.5 6.5h11" stroke-linecap="round" />
            </svg>
            每日盈亏
          </span>
        </RouterLink>
        <RouterLink to="/history">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <path d="M3 8a5 5 0 1 0 1.4-3.5M3 2.5v2.8h2.8" stroke-linecap="round" stroke-linejoin="round" />
              <path d="M8 5.2V8l2 1.2" stroke-linecap="round" />
            </svg>
            历史与导出
          </span>
        </RouterLink>
      </div>

      <div class="sidebar-bottom" role="group" aria-label="系统">
        <RouterLink to="/system">
          <span class="nav-link-main">
            <svg class="nav-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <circle cx="8" cy="8" r="2.2" />
              <path d="M8 2v1.6M8 12.4V14M2 8h1.6M12.4 8H14M3.8 3.8l1.1 1.1M11.1 11.1l1.1 1.1M12.2 3.8l-1.1 1.1M4.9 11.1l-1.1 1.1" stroke-linecap="round" />
            </svg>
            系统管理
          </span>
        </RouterLink>
      </div>
    </nav>
  </aside>
</template>
