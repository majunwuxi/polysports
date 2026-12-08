import { defineComponent, h, KeepAlive } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import SportsCenter from '../src/views/SportsCenter.vue'
import { session } from '../src/auth'

const json = (data: unknown, status = 200) =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => (status >= 200 && status < 300 ? { data } : { error: { message: '模拟错误' } }),
  }) as Response

const team = (id: string, zh: string) => ({
  id,
  source_name: id,
  name_zh: zh,
  translation_status: 'verified',
  logo_url: null,
})

const makeGame = (id: string, status: string, homeScore: number | null, awayScore: number | null, matched = false) => ({
  id,
  provider: 'polymarket',
  external_id: 'ext-' + id,
  starts_at: '2026-11-29T12:00:00Z',
  status,
  home_team: team('Home-' + id, '主队' + id),
  away_team: team('Away-' + id, '客队' + id),
  home_score: homeScore,
  away_score: awayScore,
  league: { name: '测试联赛' },
  last_synced_at: '2026-11-29T09:00:00Z',
  result_binding_state: 'bound',
  result_detected_at: null,
  result_check_at: null,
  has_matched_order: matched,
})

const DummyCombos = defineComponent({
  name: 'Combos',
  render: () => h('div', '模拟组合页'),
})

const Shell = defineComponent({
  render() {
    return h(RouterView, null, {
      default: ({ Component, route }: any) =>
        h(KeepAlive, { include: ['SportsCenter', 'Combos'] }, () =>
          Component ? h(Component, { key: route.path }) : null,
        ),
    })
  },
})

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: '/sports/:sport', component: SportsCenter },
    { path: '/combos', component: DummyCombos },
  ],
})

beforeEach(async () => {
  vi.useFakeTimers()
  session.csrf = 'mock-csrf'
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
  await router.push('/sports/football')
  await router.isReady()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('赛事中心 30 秒后台无感刷新与驻留体验', () => {
  it('默认单页容量提升至 100，足球与 NBA 每隔 30 秒静默更新比分与绑定统计，无加载闪烁', async () => {
    let tick = 0
    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/games?')) {
        tick++
        const score = tick === 1 ? null : 2
        const st = tick === 1 ? 'scheduled' : 'live'
        return Promise.resolve(json({ items: [makeGame('1', st, score, score === null ? null : 1)], next_cursor: null }))
      }
      if (url.includes('/sync-runs')) return Promise.resolve(json({ items: [] }))
      if (url.startsWith('/api/v1/result-bindings/summary')) {
        return Promise.resolve(
          json({
            sport: 'football',
            as_of: '2026-11-29T09:00:00Z',
            totals: {
              total: 2,
              bound: tick >= 2 ? 2 : 1,
              pending: 0,
              needs_review: tick >= 2 ? 0 : 1,
              unbound: 0,
              ready_to_confirm: 0,
            },
            items: [],
            has_more: false,
          }),
        )
      }
      return Promise.resolve(json(null))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(SportsCenter, { global: { plugins: [router] } })
    await flushPromises()
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes('limit=100'))).toBe(true)
    expect(view.find('.game-scoreboard').exists()).toBe(false)
    expect(view.findAll('.binding-metrics strong').map(el => el.text())).toEqual(['1', '0', '1'])

    await vi.advanceTimersByTimeAsync(29_000)
    expect(tick).toBe(1)

    await vi.advanceTimersByTimeAsync(1_000)
    await flushPromises()
    expect(tick).toBe(2)
    expect(view.text()).not.toContain('正在加载…')
    expect(view.text()).not.toContain('正在加载赛果绑定状态…')
    expect(view.get('.game-scoreboard').text()).toContain('当前比分')
    expect(view.findAll('.game-scoreboard strong').map(el => el.text())).toEqual(['2', '1'])
    expect(view.findAll('.binding-metrics strong').map(el => el.text())).toEqual(['0', '0', '2'])

    await router.push('/sports/nba')
    await flushPromises()
    const callsAfterSwitch = fetchMock.mock.calls.filter(([u]) => String(u).includes('sport=nba')).length
    await vi.advanceTimersByTimeAsync(30_000)
    await flushPromises()
    const callsAfterPoll = fetchMock.mock.calls.filter(([u]) => String(u).includes('sport=nba')).length
    expect(callsAfterPoll).toBeGreaterThan(callsAfterSwitch)

    view.unmount()
  })

  it('已加载多页赛事时，切去其他页面下单再返回或后台轮询均长期驻留全部已展开比赛并恢复滚动位置', async () => {
    const page1Initial = Array.from({ length: 100 }, (_, i) => makeGame(String(i + 1), 'scheduled', null, null))
    const page2 = [makeGame('101', 'scheduled', null, null), makeGame('102', 'scheduled', null, null)]
    let callNo = 0

    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/games?')) {
        callNo++
        if (url.includes('cursor=p2')) return Promise.resolve(json({ items: page2, next_cursor: 'p3' }))
        if (callNo === 1) return Promise.resolve(json({ items: page1Initial, next_cursor: 'p2' }))
        if (callNo === 3) {
          // 模拟在组合页下单后切回赛事中心：第 1 场变为已成交，同时列表不收缩回 100 场
          const updated = page1Initial.map((g, idx) => (idx === 0 ? makeGame('1', 'live', 1, 0, true) : g))
          return Promise.resolve(json({ items: updated, next_cursor: 'p2' }))
        }
        return Promise.resolve(json(null, 503))
      }
      if (url.includes('/sync-runs')) return Promise.resolve(json({ items: [] }))
      if (url.startsWith('/api/v1/result-bindings/summary')) {
        return Promise.resolve(
          json({
            sport: 'football',
            as_of: '2026-11-29T09:00:00Z',
            totals: { total: 0, bound: 0, pending: 0, needs_review: 0, unbound: 0, ready_to_confirm: 0 },
            items: [],
            has_more: false,
          }),
        )
      }
      return Promise.resolve(json(null))
    })
    vi.stubGlobal('fetch', fetchMock)
    const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
    Object.defineProperty(window, 'scrollY', { value: 640, writable: true, configurable: true })

    const view = mount(Shell, { global: { plugins: [router] } })
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(100)

    // 点击“加载更多”展开到 102 场
    await view.get('button.more').trigger('click')
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(102)

    // 离开去组合页下单，再返回足球赛事中心
    await router.push('/combos')
    await flushPromises()
    expect(view.text()).toContain('模拟组合页')

    await router.push('/sports/football')
    await flushPromises()

    // 全部 102 场依然驻留，不截断回 100 场；第 1 场状态已静默同步为已成交粉色卡片；滚动条位置被恢复
    expect(view.findAll('.game-card')).toHaveLength(102)
    expect(view.findAll('.game-card')[0].classes()).toContain('has-matched-order')
    expect(scrollSpy).toHaveBeenCalledWith(0, 640)

    // 后台偶发 503 时保留 102 场且不弹错误
    await vi.advanceTimersByTimeAsync(30_000)
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(102)
    expect(view.text()).not.toContain('赛事加载失败')

    // 标签页切后台暂停轮询
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    const beforeHiddenCount = fetchMock.mock.calls.length
    await vi.advanceTimersByTimeAsync(60_000)
    await flushPromises()
    expect(fetchMock.mock.calls.length).toBe(beforeHiddenCount)

    scrollSpy.mockRestore()
    view.unmount()
  })

  it('在 KeepAlive 下从 NBA 切到足球再切回 NBA 时，绝不混入足球赛事', async () => {
    const nbaGames = Array.from({ length: 4 }, (_, i) => makeGame(`nba-${i + 1}`, 'scheduled', null, null))
    const footballGames = Array.from({ length: 6 }, (_, i) => makeGame(`fb-${i + 1}`, 'scheduled', null, null))

    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/games?')) {
        if (url.includes('sport=nba')) return Promise.resolve(json({ items: nbaGames, next_cursor: null }))
        return Promise.resolve(json({ items: footballGames, next_cursor: null }))
      }
      if (url.includes('/sync-runs')) return Promise.resolve(json({ items: [] }))
      if (url.startsWith('/api/v1/result-bindings/summary')) {
        return Promise.resolve(
          json({
            sport: 'football',
            as_of: '2026-11-30T06:00:00Z',
            totals: { total: 0, bound: 0, pending: 0, needs_review: 0, unbound: 0, ready_to_confirm: 0 },
            items: [],
            has_more: false,
          }),
        )
      }
      return Promise.resolve(json(null))
    })
    vi.stubGlobal('fetch', fetchMock)

    await router.push('/sports/nba')
    await router.isReady()
    const view = mount(Shell, { global: { plugins: [router] } })
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(4)
    expect(view.text()).not.toContain('主队fb-1')

    // 切到足球赛事中心（6 场）
    await router.push('/sports/football')
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(6)
    expect(view.text()).toContain('主队fb-1')

    // 再切回 NBA 赛事中心：必须只显示 4 场 NBA，绝不能混入足球
    await router.push('/sports/nba')
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(4)
    expect(view.text()).toContain('主队nba-1')
    expect(view.text()).not.toContain('主队fb-1')

    view.unmount()
  })

  it('已缓存的 KeepAlive 赛事中心切回并携带 ?game= 参数时也能打开比赛详情弹窗', async () => {
    const g1 = makeGame('1', 'scheduled', null, null)
    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/games?')) {
        return Promise.resolve(json({ items: [g1], next_cursor: null }))
      }
      if (url === '/api/v1/games/1') return Promise.resolve(json({ ...g1, recent_revisions: [] }))
      if (url === '/api/v1/games/1/live-markets') {
        return Promise.resolve(json({ match_status: 'source_identity', observed_at: '2026-11-29T09:00:00Z', events: [] }))
      }
      if (url === '/api/v1/games/1/result-binding') return Promise.resolve(json(null))
      if (url.startsWith('/api/v1/trade-intents') || url.startsWith('/api/v1/combo-rfqs') || url.startsWith('/api/v1/wallet-combo-activity')) {
        return Promise.resolve(json({ items: [] }))
      }
      if (url.includes('/sync-runs')) return Promise.resolve(json({ items: [] }))
      if (url.startsWith('/api/v1/result-bindings/summary')) {
        return Promise.resolve(
          json({
            sport: 'football',
            as_of: '2026-11-29T09:00:00Z',
            totals: { total: 0, bound: 0, pending: 0, needs_review: 0, unbound: 0, ready_to_confirm: 0 },
            items: [],
            has_more: false,
          }),
        )
      }
      return Promise.resolve(json(null))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(Shell, { global: { plugins: [router] } })
    await flushPromises()
    expect(view.findAll('.game-card')).toHaveLength(1)

    // 先切走让 SportsCenter 进入 KeepAlive 缓存
    await router.push('/combos')
    await flushPromises()
    expect(view.text()).toContain('模拟组合页')

    // 携带 ?game=1 返回赛事中心，应自动打开比赛详情弹窗
    await router.push('/sports/football?game=1')
    await flushPromises()

    const dialog = view.get('dialog.game-dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    expect(dialog.text()).toContain('主队1')
    expect(dialog.text()).toContain('客队1')

    view.unmount()
  })
})
