<script setup lang="ts">
import { computed } from 'vue'
import { formatSummaryMoney, useWalletSummaryLifecycle, walletSummary } from '../composables/useWalletSummary'
import { formatDateTimeSeconds } from '../utils/format'

defineProps<{ breadcrumb: string; username: string }>()
const emit = defineEmits<{ signOut: [] }>()

useWalletSummaryLifecycle()

const assetTooltip = computed(() => {
  const parts = [
    `可用余额：${formatSummaryMoney(walletSummary.balance)} pUSD`,
    `未结算投入：${formatSummaryMoney(walletSummary.unsettledStake)} pUSD`,
    `资产总额：${formatSummaryMoney(walletSummary.totalAssets)} pUSD`,
  ]
  if (walletSummary.walletCount > 1) {
    parts.push(`已配置 ${walletSummary.walletCount} 个钱包合计`)
  }
  if (walletSummary.checkedAt) {
    parts.push(`更新于 ${formatDateTimeSeconds(walletSummary.checkedAt)} UTC+8`)
  }
  return parts.join(' | ')
})
</script>

<template>
  <div class="workspace-top">
    <span class="breadcrumb">{{ breadcrumb }}</span>
    <div class="account">
      <RouterLink to="/wallets" class="topbar-assets" :title="assetTooltip">
        <span class="sr-only">钱包状态</span>
        <span class="topbar-assets-item">余额 <strong>{{ formatSummaryMoney(walletSummary.balance) }}</strong></span>
        <span class="topbar-assets-sep" aria-hidden="true">·</span>
        <span class="topbar-assets-item">总资产 <strong>{{ formatSummaryMoney(walletSummary.totalAssets) }}</strong> <small>pUSD</small></span>
      </RouterLink>
      <span>{{ username }}</span>
      <button class="text-button" @click="emit('signOut')">退出</button>
    </div>
  </div>
</template>
