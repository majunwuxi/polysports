import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import QuickCombo from '../src/views/QuickCombo.vue'
import { session } from '../src/auth'
import { addMinutesBeijing, defaultQuickComboWindow } from '../src/utils/quickComboTime'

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

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: '/quick-combo', component: QuickCombo },
    { path: '/combos', component: { template: '<div>组合页</div>' } },
    { path: '/sports/:sport(football|nba)', component: { template: '<div>赛事中心</div>' } },
  ],
})

beforeEach(async () => {
  vi.useFakeTimers()
  // 北京时间 2026-12-08 08:25:00 (UTC+8) = 2026-12-08T00:25:00Z
  vi.setSystemTime(new Date('2026-12-08T00:25:00Z'))
  session.csrf = 'mock-csrf'
  session.username = 'mock-admin'
  session.authenticated = true
  localStorage.clear()
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
  await router.push('/quick-combo')
  await router.isReady()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('快速组合时间窗与页面交互', () => {
  it('默认开始时间为下一个整点，默认结束时间为开始后 80 分钟', () => {
    const win = defaultQuickComboWindow(new Date('2026-12-08T00:25:00Z'))
    expect(win).toEqual({
      start: '2026-12-08T09:00',
      end: '2026-12-08T10:20',
    })
    expect(addMinutesBeijing('2026-12-08T23:30', 80)).toBe('2026-12-09T00:50')
  })

  it('修改开始时间联动更新结束时间 (+80 分钟)，修改结束时间不联动开始时间', async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/quick-combo/games')) {
        return Promise.resolve(json({ observed_at: '2026-12-08T00:25:00Z', items: [], failed_count: 0 }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    const inputs = view.findAll('input[type="datetime-local"]')
    expect((inputs[0].element as HTMLInputElement).value).toBe('2026-12-08T09:00')
    expect((inputs[1].element as HTMLInputElement).value).toBe('2026-12-08T10:20')

    // 改开始时间 -> 结束时间自动变 +80 分钟
    await inputs[0].setValue('2026-12-08T14:00')
    await inputs[0].trigger('change')
    await flushPromises()
    expect((inputs[0].element as HTMLInputElement).value).toBe('2026-12-08T14:00')
    expect((inputs[1].element as HTMLInputElement).value).toBe('2026-12-08T15:20')

    // 改结束时间 -> 开始时间不变
    await inputs[1].setValue('2026-12-08T16:45')
    await inputs[1].trigger('change')
    await flushPromises()
    expect((inputs[0].element as HTMLInputElement).value).toBe('2026-12-08T14:00')
    expect((inputs[1].element as HTMLInputElement).value).toBe('2026-12-08T16:45')

    view.unmount()
  })

  it('展示足球胜平负与大小球、支持切换 NBA、每 60 秒自动刷新价格并加入底部组合草稿', async () => {
    let pollRound = 0
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/quick-combo/games?sport=football')) {
        pollRound++
        const yesPrice = pollRound === 1 ? '0.52' : pollRound === 2 ? '0.61' : '0.70'
        return Promise.resolve(
          json({
            observed_at: pollRound === 1 ? '2026-12-08T00:25:00Z' : '2026-12-08T00:26:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-fb-1',
                provider: 'polymarket',
                sport: 'football',
                starts_at: '2026-12-08T01:30:00Z',
                status: 'scheduled',
                home_team: team('Arsenal', '阿森纳'),
                away_team: team('Chelsea', '切尔西'),
                league: { name: '英超' },
                events: [
                  {
                    id: 'ev-1',
                    title: 'Arsenal vs Chelsea',
                    slug: 'arsenal-chelsea',
                    markets: [
                      {
                        id: 'm-ml',
                        group: '主胜',
                        question: 'Arsenal win?',
                        type: 'moneyline',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Yes', price: yesPrice },
                          { label: 'No', price: '0.48' },
                        ],
                      },
                      {
                        id: 'm-tot',
                        group: 'O/U 2.5',
                        question: 'Over/Under 2.5',
                        type: 'totals',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Over', price: '0.54' },
                          { label: 'Under', price: '0.46' },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url.startsWith('/api/v1/quick-combo/games?sport=nba')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-08T00:26:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-nba-1',
                provider: 'polymarket',
                sport: 'nba',
                starts_at: '2026-12-08T01:40:00Z',
                status: 'scheduled',
                home_team: team('Lakers', '湖人'),
                away_team: team('Celtics', '凯尔特人'),
                league: { name: 'NBA' },
                events: [
                  {
                    id: 'ev-nba',
                    title: 'Lakers vs Celtics',
                    slug: 'lakers-celtics',
                    markets: [
                      {
                        id: 'm-nba-ml',
                        group: '独赢',
                        question: 'Lakers vs Celtics',
                        type: 'moneyline',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [{ label: 'Lakers', price: '0.45' }],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url === '/api/v1/games/g-fb-1/prepare-selection' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}'))
        if (body.market_id === 'm-tot') {
          return Promise.resolve(json({ market_link_id: 'link-2', outcome_id: 'out-2' }))
        }
        return Promise.resolve(json({ market_link_id: 'link-1', outcome_id: 'out-1' }))
      }
      if (url === '/api/v1/combo-legs/link-1/out-1') {
        return Promise.resolve(json({ accepting_orders: true }))
      }
      if (url === '/api/v1/combo-legs/link-2/out-2') {
        return Promise.resolve(json({ accepting_orders: true }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    expect(view.text()).toContain('阿森纳')
    expect(view.text()).toContain('胜平负')
    expect(view.text()).toContain('大小球')
    expect(view.text()).toContain('52.0%')

    // 推进 60 秒触发自动刷新
    await vi.advanceTimersByTimeAsync(60_000)
    await flushPromises()
    expect(pollRound).toBe(2)
    expect(view.text()).toContain('61.0%')

    // 点击选项加入底部组合草稿
    const yesBtn = view.findAll('button.quick-combo-outcome').find(b => b.text().includes('Yes'))!
    await yesBtn.trigger('click')
    await flushPromises()

    expect(view.find('.combo-tray').exists()).toBe(true)
    expect(view.find('.combo-tray').text()).toContain('已选 1 腿')
    expect(view.find('.combo-tray').text()).toContain('参考价 61.0%（仅供参考）')
    const saved = JSON.parse(localStorage.getItem('polysports_combo_legs') || '[]')
    expect(saved).toHaveLength(1)
    expect(saved[0].market_link_id).toBe('link-1')
    expect(saved[0].outcome_id).toBe('out-1')
    expect(saved[0].label).toBe('阿森纳 对 切尔西 · 主胜 · Yes')
    expect(saved[0].reference_price).toBe('0.61')

    // 再加入第 2 腿并展开底部明细，检查单腿参考价与参考组合价 (0.61 * 0.54 = 32.9%)
    const overBtn = view.findAll('button.quick-combo-outcome').find(b => b.text().includes('Over'))!
    await overBtn.trigger('click')
    await flushPromises()
    expect(view.find('.combo-tray').text()).toContain('已选 2 腿')
    expect(view.find('.combo-tray').text()).toContain('参考组合价 32.9%（仅供参考）')

    await view.find('.combo-tray-summary button').trigger('click')
    await flushPromises()
    expect(view.find('.combo-tray ul').text()).toContain('参考价 61.0%')
    expect(view.find('.combo-tray ul').text()).toContain('参考价 54.0%')

    // 下一次 60 秒静默刷新更新页面价格为 70.0% 时，底部参考价同步更新 (0.70 * 0.54 = 37.8%)
    await vi.advanceTimersByTimeAsync(60_000)
    await flushPromises()
    expect(view.find('.combo-tray').text()).toContain('参考组合价 37.8%（仅供参考）')
    expect(view.find('.combo-tray ul').text()).toContain('参考价 70.0%')

    // 切换到 NBA
    const nbaBtn = view.findAll('button.quick-combo-tab').find(b => b.text() === 'NBA')!
    await nbaBtn.trigger('click')
    await flushPromises()
    expect(view.text()).toContain('湖人')
    expect(view.text()).toContain('胜负')

    const nbaLink = view.get('a.quick-combo-matchup-link')
    expect(nbaLink.attributes('href')).toBe('/sports/nba?game=g-nba-1')

    view.unmount()
  })

  it('点击比赛卡片队名超链接后直接在当前页弹出比赛详情弹窗，且关闭后停留在快速组合页', async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url.startsWith('/api/v1/quick-combo/games?sport=football')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-08T00:25:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-fb-link',
                provider: 'polymarket',
                sport: 'football',
                starts_at: '2026-12-08T01:30:00Z',
                status: 'scheduled',
                home_team: team('AEK', '雅典AEK'),
                away_team: team('Galatasaray', '加拉塔萨雷'),
                league: { name: '欧冠' },
                events: [
                  {
                    id: 'ev-1',
                    title: 'AEK vs Galatasaray',
                    slug: 'aek-galatasaray',
                    markets: [
                      {
                        id: 'm-ml',
                        group: 'AEK',
                        question: 'AEK win?',
                        type: 'moneyline',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [{ label: 'Yes', price: '0.395', has_filled_order: false }],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url === '/api/v1/games/g-fb-link') {
        return Promise.resolve(
          json({
            id: 'g-fb-link',
            provider: 'polymarket',
            external_id: 'ext-fb-link',
            sport: 'football',
            starts_at: '2026-12-08T01:30:00Z',
            status: 'scheduled',
            home_team: team('AEK', '雅典AEK'),
            away_team: team('Galatasaray', '加拉塔萨雷'),
            home_score: null,
            away_score: null,
            league: { name: '欧冠' },
            last_synced_at: '2026-12-08T00:20:00Z',
            result_binding_state: null,
            result_detected_at: null,
            recent_revisions: [],
          }),
        )
      }
      if (url === '/api/v1/games/g-fb-link/live-markets') {
        return Promise.resolve(json({ match_status: 'source_identity', observed_at: '2026-12-08T00:25:00Z', events: [] }))
      }
      if (url === '/api/v1/games/g-fb-link/result-binding') return Promise.resolve(json(null))
      if (url.startsWith('/api/v1/trade-intents') || url.startsWith('/api/v1/combo-rfqs') || url.startsWith('/api/v1/wallet-combo-activity')) {
        return Promise.resolve(json({ items: [] }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    const link = view.get('a.quick-combo-matchup-link')
    expect(link.text()).toContain('雅典AEK')
    expect(link.text()).toContain('加拉塔萨雷')
    expect(link.attributes('href')).toBe('/sports/football?game=g-fb-link')

    await link.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/quick-combo')
    const dialog = view.get('dialog.game-dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    expect(dialog.text()).toContain('赛事详情')
    expect(dialog.text()).toContain('雅典AEK')
    expect(dialog.text()).toContain('加拉塔萨雷')
    expect(dialog.text()).toContain('本场订单')

    await dialog.get('button.dialog-close').trigger('click')
    await flushPromises()
    expect((dialog.element as HTMLDialogElement).open).toBe(false)
    expect(router.currentRoute.value.fullPath).toBe('/quick-combo')

    view.unmount()
  })

  it('已成交的选项以红底高亮 (is-filled) 且仍可加入组合草稿', async () => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/quick-combo/games')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-08T00:25:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-fb-filled',
                provider: 'polymarket',
                sport: 'football',
                starts_at: '2026-12-08T01:30:00Z',
                status: 'scheduled',
                home_team: team('Arsenal', '阿森纳'),
                away_team: team('Chelsea', '切尔西'),
                league: { name: '英超' },
                events: [
                  {
                    id: 'ev-1',
                    title: 'Arsenal vs Chelsea',
                    slug: 'arsenal-chelsea',
                    markets: [
                      {
                        id: 'm-ml',
                        group: '主胜',
                        question: 'Arsenal win?',
                        type: 'moneyline',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Yes', price: '0.55', has_filled_order: true },
                          { label: 'No', price: '0.45', has_filled_order: false },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url === '/api/v1/games/g-fb-filled/prepare-selection' && init?.method === 'POST') {
        return Promise.resolve(json({ market_link_id: 'link-filled', outcome_id: 'out-filled' }))
      }
      if (url === '/api/v1/combo-legs/link-filled/out-filled') {
        return Promise.resolve(json({ accepting_orders: true }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    const buttons = view.findAll('button.quick-combo-outcome')
    const yesBtn = buttons.find(b => b.text().includes('Yes'))!
    const noBtn = buttons.find(b => b.text().includes('No'))!

    expect(yesBtn.classes()).toContain('is-filled')
    expect(yesBtn.attributes('title')).toBe('该选项已有成交记录')
    expect(noBtn.classes()).not.toContain('is-filled')
    expect(noBtn.attributes('title')).toBeUndefined()
    expect(view.find('.quick-combo-legend-filled').text()).toBe('红底')

    await yesBtn.trigger('click')
    await flushPromises()
    expect(yesBtn.classes()).toContain('is-filled')
    expect(yesBtn.classes()).toContain('is-selected')
    expect(view.find('.combo-tray').text()).toContain('已选 1 腿')

    view.unmount()
  })

  it('展示让球市场并排序、比赛头显示中英文队名且样式保留顶部吸顶', async () => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/quick-combo/games?sport=football')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-08T00:25:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-fb-spread',
                provider: 'polymarket',
                sport: 'football',
                starts_at: '2026-12-08T01:30:00Z',
                status: 'scheduled',
                home_team: team('Arsenal', '阿森纳'),
                away_team: { ...team('Chelsea', ''), name_zh: null, translation_status: 'missing' },
                league: { name: '英超' },
                events: [
                  {
                    id: 'ev-fb',
                    title: 'Arsenal vs Chelsea',
                    slug: 'arsenal-chelsea',
                    markets: [
                      {
                        id: 'm-fb-spread',
                        group: 'Spread: Arsenal (-1.5)',
                        question: 'Spread: Arsenal (-1.5)',
                        type: 'spreads',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Arsenal -1.5', price: '0.41' },
                          { label: 'Chelsea +1.5', price: '0.59' },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url.startsWith('/api/v1/quick-combo/games?sport=nba')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-08T00:26:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-nba-spread',
                provider: 'polymarket',
                sport: 'nba',
                starts_at: '2026-12-08T02:00:00Z',
                status: 'scheduled',
                home_team: team('Pacers', '印第安纳步行者'),
                away_team: team('Warriors', '金州勇士'),
                league: { name: 'NBA' },
                events: [
                  {
                    id: 'ev-nba',
                    title: 'Pacers vs. Warriors',
                    slug: 'pacers-warriors',
                    markets: [
                      {
                        id: 'm-nba-spread-45',
                        group: 'Spread: Warriors (-4.5)',
                        question: 'Spread: Warriors (-4.5)',
                        type: 'spreads',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Warriors -4.5', price: '0.38' },
                          { label: 'Pacers +4.5', price: '0.62' },
                        ],
                      },
                      {
                        id: 'm-nba-spread-15',
                        group: 'Spread: Warriors (-1.5)',
                        question: 'Spread: Warriors (-1.5)',
                        type: 'spreads',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Warriors -1.5', price: '0.51' },
                          { label: 'Pacers +1.5', price: '0.49' },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url === '/api/v1/games/g-nba-spread/prepare-selection' && init?.method === 'POST') {
        return Promise.resolve(json({ market_link_id: 'link-spread', outcome_id: 'out-spread' }))
      }
      if (url === '/api/v1/combo-legs/link-spread/out-spread') {
        return Promise.resolve(json({ accepting_orders: true }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    // 足球：显示让球分组，且主队有中文+英文，客队中文缺失时不重复显示英文
    expect(view.find('.quick-combo-group h3').text()).toBe('让球')
    const fbPrimaries = view.findAll('.quick-combo-team-primary').map(el => el.text())
    const fbEnglish = view.findAll('.quick-combo-team-en').map(el => el.text())
    expect(fbPrimaries).toEqual(['阿森纳', 'Chelsea'])
    expect(fbEnglish).toEqual(['Arsenal'])

    // 切换到 NBA：显示中英文队名、按绝对值升序展示让球盘口并支持加入组合
    const nbaBtn = view.findAll('button.quick-combo-tab').find(b => b.text() === 'NBA')!
    await nbaBtn.trigger('click')
    await flushPromises()

    expect(view.findAll('.quick-combo-team-primary').map(el => el.text())).toEqual(['印第安纳步行者', '金州勇士'])
    expect(view.findAll('.quick-combo-team-en').map(el => el.text())).toEqual(['Pacers', 'Warriors'])
    expect(view.find('.quick-combo-group h3').text()).toBe('让球')
    expect(view.findAll('.quick-combo-market h4').map(el => el.text())).toEqual([
      'Spread: Warriors (-1.5)',
      'Spread: Warriors (-4.5)',
    ])

    const spreadBtn = view.findAll('button.quick-combo-outcome').find(b => b.text().includes('Warriors -1.5'))!
    await spreadBtn.trigger('click')
    await flushPromises()
    expect(view.find('.combo-tray').text()).toContain('已选 1 腿')
    const saved = JSON.parse(localStorage.getItem('polysports_combo_legs') || '[]')
    expect(saved[0].label).toBe('印第安纳步行者 对 金州勇士 · Spread: Warriors (-1.5) · Warriors -1.5')

    // 校验样式表：比赛头部吸顶且卡片容器为 block 布局以允许吸顶跨完整高度生效
    const css = readFileSync(resolve(__dirname, '../src/style.css'), 'utf8')
    expect(css).toMatch(/\.quick-combo-game\s*\{[^}]*display:\s*block/)
    expect(css).toMatch(/\.quick-combo-game-head\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0/)

    view.unmount()
  })

  it('NBA 让球 group 仅写 Spread -5.5 时优先使用 question 明确让分方，并在选项与组合单中标明正负让分', async () => {
    let preparePayload: Record<string, unknown> | null = null
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/v1/quick-combo/games?sport=football')) {
        return Promise.resolve(json({ observed_at: '2026-12-20T00:00:00Z', items: [], failed_count: 0 }))
      }
      if (url.startsWith('/api/v1/quick-combo/games?sport=nba')) {
        return Promise.resolve(
          json({
            observed_at: '2026-12-20T00:00:00Z',
            failed_count: 0,
            items: [
              {
                id: 'g-nba-mavs-bulls',
                provider: 'polymarket',
                sport: 'nba',
                starts_at: '2026-12-20T01:00:00Z',
                status: 'scheduled',
                home_team: team('Mavericks', '达拉斯独行侠'),
                away_team: team('Bulls', '芝加哥公牛'),
                league: { name: 'NBA' },
                events: [
                  {
                    id: 'ev-nba-mb',
                    title: 'Mavericks vs. Bulls',
                    slug: 'mavericks-bulls',
                    markets: [
                      {
                        id: 'm-mavs-55',
                        group: 'Spread -5.5',
                        question: 'Spread: Mavericks (-5.5)',
                        type: 'spreads',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Mavericks', price: '0.495' },
                          { label: 'Bulls', price: '0.505' },
                        ],
                      },
                      {
                        id: 'm-bulls-55',
                        group: 'Spread -5.5',
                        question: 'Spread: Bulls (-5.5)',
                        type: 'spreads',
                        closed: false,
                        accepting_orders: true,
                        outcomes: [
                          { label: 'Bulls', price: '0.22' },
                          { label: 'Mavericks', price: '0.78' },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          }),
        )
      }
      if (url === '/api/v1/games/g-nba-mavs-bulls/prepare-selection' && init?.method === 'POST') {
        preparePayload = JSON.parse(String(init.body || '{}'))
        return Promise.resolve(json({ market_link_id: 'link-mavs-55', outcome_id: 'out-mavs-55' }))
      }
      if (url === '/api/v1/combo-legs/link-mavs-55/out-mavs-55') {
        return Promise.resolve(json({ accepting_orders: true }))
      }
      return Promise.resolve(json({}))
    })
    vi.stubGlobal('fetch', fetchMock)

    const view = mount(QuickCombo, { global: { plugins: [router] } })
    await flushPromises()

    const nbaBtn = view.findAll('button.quick-combo-tab').find(b => b.text() === 'NBA')!
    await nbaBtn.trigger('click')
    await flushPromises()

    // 标题必须展示带队名的 question，且按让分方分组排序
    const titles = view.findAll('.quick-combo-market h4').map(el => el.text())
    expect(titles).toEqual(['Spread: Bulls (-5.5)', 'Spread: Mavericks (-5.5)'])

    // 按钮明确标出 -5.5 与 +5.5
    const buttons = view.findAll('button.quick-combo-outcome')
    expect(buttons.map(b => b.find('span').text())).toEqual([
      'Bulls -5.5',
      'Mavericks +5.5',
      'Mavericks -5.5',
      'Bulls +5.5',
    ])

    // 点击 Mavericks -5.5：后端仍发送原始 outcome_label "Mavericks"，草稿与高亮不与 Mavericks +5.5 混淆
    const mavsMinusBtn = buttons[2]
    const mavsPlusBtn = buttons[1]
    await mavsMinusBtn.trigger('click')
    await flushPromises()

    expect(preparePayload).toEqual({
      event_id: 'ev-nba-mb',
      market_id: 'm-mavs-55',
      outcome_index: 0,
      outcome_label: 'Mavericks',
    })
    expect(mavsMinusBtn.classes()).toContain('is-selected')
    expect(mavsPlusBtn.classes()).not.toContain('is-selected')
    expect(view.find('.combo-tray').text()).toContain('参考价 49.5%（仅供参考）')

    const saved = JSON.parse(localStorage.getItem('polysports_combo_legs') || '[]')
    expect(saved[0].label).toBe('达拉斯独行侠 对 芝加哥公牛 · Spread: Mavericks (-5.5) · Mavericks -5.5')

    view.unmount()
  })
})
