<script setup lang="ts">
import BackToTop from './components/BackToTop.vue'
const cachedViews = ['Dashboard', 'SportsCenter', 'Orders', 'History', 'PnlCalendar', 'Combos', 'QuickCombo', 'Wallets', 'SystemPage']
</script>

<template>
  <RouterView v-slot="{ Component, route }">
    <KeepAlive :include="cachedViews">
      <component :is="Component" :key="route.path" />
    </KeepAlive>
  </RouterView>
  <BackToTop />
</template>
