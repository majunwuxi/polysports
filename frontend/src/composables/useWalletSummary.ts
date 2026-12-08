import { onMounted, onUnmounted, reactive } from 'vue'
import { api } from '../api'
import { session } from '../auth'

const REFRESH_MS = 60_000

export type WalletSummaryState = {
  walletCount: number
  balance: string | null
  balanceComplete: boolean
  unsettledStake: string | null
  totalAssets: string | null
  checkedAt: string | null
  loading: boolean
}

export const walletSummary = reactive<WalletSummaryState>({
  walletCount: 0,
  balance: null,
  balanceComplete: false,
  unsettledStake: null,
  totalAssets: null,
  checkedAt: null,
  loading: false,
})

let lastFetchedAt = 0
let inFlight: Promise<void> | null = null
let activeConsumers = 0
let pollTimer: ReturnType<typeof setInterval> | null = null

export function formatSummaryMoney(value: string | null): string {
  if (value === null || value === '') return '—'
  const num = Number(value)
  return Number.isFinite(num) ? num.toFixed(2) : '—'
}

export function resetWalletSummaryForTest() {
  walletSummary.walletCount = 0
  walletSummary.balance = null
  walletSummary.balanceComplete = false
  walletSummary.unsettledStake = null
  walletSummary.totalAssets = null
  walletSummary.checkedAt = null
  walletSummary.loading = false
  lastFetchedAt = 0
  inFlight = null
}

export async function refreshWalletSummary(force = false): Promise<void> {
  if (!session.authenticated) return
  if (inFlight) return inFlight
  if (!force && lastFetchedAt > 0 && Date.now() - lastFetchedAt < REFRESH_MS) return

  walletSummary.loading = true
  inFlight = (async () => {
    try {
      const data = await api('/wallets/summary')
      walletSummary.walletCount = Number(data?.wallet_count ?? 0)
      walletSummary.balance = data?.balance ?? null
      walletSummary.balanceComplete = Boolean(data?.balance_complete)
      walletSummary.unsettledStake = data?.unsettled_stake ?? null
      walletSummary.totalAssets = data?.total_assets ?? null
      walletSummary.checkedAt = data?.checked_at ?? null
      lastFetchedAt = Date.now()
    } catch {
      // 顶部资产栏静默降级为占位显示，不阻塞页面正常操作
    } finally {
      walletSummary.loading = false
      inFlight = null
    }
  })()
  return inFlight
}

function handleVisibilityChange() {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    if (Date.now() - lastFetchedAt >= REFRESH_MS) {
      void refreshWalletSummary()
    }
  }
}

export function useWalletSummaryLifecycle() {
  onMounted(() => {
    activeConsumers++
    if (activeConsumers === 1) {
      pollTimer = setInterval(() => {
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
        void refreshWalletSummary()
      }, REFRESH_MS)
      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', handleVisibilityChange)
      }
    }
    void refreshWalletSummary()
  })

  onUnmounted(() => {
    activeConsumers = Math.max(0, activeConsumers - 1)
    if (activeConsumers === 0) {
      if (pollTimer !== null) {
        clearInterval(pollTimer)
        pollTimer = null
      }
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibilityChange)
      }
    }
  })
}
