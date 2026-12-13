import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AppSidebar from '../src/components/AppSidebar.vue'
import AppTopbar from '../src/components/AppTopbar.vue'
import { session } from '../src/auth'
import { resetWalletSummaryForTest } from '../src/composables/useWalletSummary'
import { notifyComboDraftChanged } from '../src/utils/comboDraft'

const json = (data: unknown, status = 200) =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => (status >= 200 && status < 300 ? { data } : { error: { message: '模拟错误' } }),
  }) as Response

const Blank = { template: '<div />' }

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: '/', component: Blank },
    { path: '/sports/football', component: Blank },
    { path: '/sports/nba', component: Blank },
    { path: '/quick-combo', component: Blank },
    { path: '/combos', component: Blank },
    { path: '/orders', component: Blank },
    { path: '/pnl-calendar', component: Blank },
    { path: '/history', component: Blank },
    { path: '/wallets', component: Blank },
    { path: '/system', component: Blank },
  ],
})

beforeEach(async () => {
  resetWalletSummaryForTest()
  session.authenticated = true
  session.username = 'admin'
  session.csrf = 'mock-csrf'
  localStorage.clear()
  await router.push('/')
  await router.isReady()
})

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  resetWalletSummaryForTest()
})

describe('顶部资产栏与精细化侧边栏', () => {
  it('顶部栏显示钱包余额与总资产，点击跳转至钱包状态页', async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url === '/api/v1/wallets/summary') {
        return Promise.resolve(
          json({
            wallet_count: 2,
            balance: '120.5',
            balance_complete: true,
            unsettled_stake: '65',
            total_assets: '185.5',
            checked_at: '2026-12-08T02:30:00Z',
          }),
        )
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(AppTopbar, {
      props: { breadcrumb: '工作台 / 总览', username: 'admin' },
      global: { plugins: [router] },
    })
    await flushPromises()

    const assetsPill = view.get('.topbar-assets')
    expect(assetsPill.text()).toContain('余额 120.50')
    expect(assetsPill.text()).toContain('总资产 185.50 pUSD')
    expect(assetsPill.attributes('title')).toContain('未结算投入：65.00 pUSD')

    await assetsPill.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/wallets')

    view.unmount()
  })

  it('侧边栏按 3 组加底部系统管理展示，移除钱包状态并在组合交易显示草稿角标', async () => {
    localStorage.setItem(
      'polysports_combo_legs',
      JSON.stringify([
        { market_link_id: 'l1', outcome_id: 'o1', label: 'A vs B · 主胜 · Yes' },
        { market_link_id: 'l2', outcome_id: 'o2', label: 'C vs D · 大小球 · Over' },
      ]),
    )

    const view = mount(AppSidebar, {
      props: { open: false },
      global: { plugins: [router] },
    })
    await flushPromises()

    expect(view.text()).not.toContain('钱包状态')
    const groups = view.findAll('.nav-group, .sidebar-bottom')
    expect(groups).toHaveLength(4)

    const hrefs = view.findAll('nav a').map(link => link.attributes('href'))
    expect(hrefs).toEqual([
      '/',
      '/sports/football',
      '/sports/nba',
      '/quick-combo',
      '/combos',
      '/orders',
      '/pnl-calendar',
      '/history',
      '/system',
    ])

    expect(view.get('.nav-badge').text()).toBe('2')
    expect(view.get('.sidebar-bottom').text()).toContain('系统管理')

    view.unmount()
  })

  it('同标签页删减或清空组合腿后立即同步侧边栏角标', async () => {
    localStorage.setItem(
      'polysports_combo_legs',
      JSON.stringify([
        { market_link_id: 'l1', outcome_id: 'o1', label: 'A vs B · 主胜 · Yes' },
        { market_link_id: 'l2', outcome_id: 'o2', label: 'C vs D · 大小球 · Over' },
      ]),
    )

    const view = mount(AppSidebar, {
      props: { open: false },
      global: { plugins: [router] },
    })
    await flushPromises()
    expect(view.get('.nav-badge').text()).toBe('2')

    localStorage.setItem(
      'polysports_combo_legs',
      JSON.stringify([{ market_link_id: 'l1', outcome_id: 'o1', label: 'A vs B · 主胜 · Yes' }]),
    )
    notifyComboDraftChanged()
    await flushPromises()
    expect(view.get('.nav-badge').text()).toBe('1')

    localStorage.removeItem('polysports_combo_legs')
    notifyComboDraftChanged()
    await flushPromises()
    expect(view.find('.nav-badge').exists()).toBe(false)

    view.unmount()
  })
})
