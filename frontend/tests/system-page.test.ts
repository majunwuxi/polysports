import { mount, flushPromises } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import SystemPage from '../src/views/SystemPage.vue'
import { session } from '../src/auth'

const json = (data: unknown) => ({ ok: true, status: 200, json: async () => ({ data }) }) as Response
const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/system', component: SystemPage }] })

beforeEach(async () => {
  session.username = 'mock-admin'
  session.csrf = 'mock-csrf'
  await router.push('/system')
  await router.isReady()
})
afterEach(() => vi.unstubAllGlobals())

it('任务状态按前20小时至后24小时查询，并显示对应比赛', async () => {
  const targetTime = new Date().toISOString()
  const job = {
    id: 'job-1', kind: 'result_poll', status: 'pending', due_at: targetTime,
    attempt_count: 0, failure_count: 3, last_error_code: null, last_error_summary: null,
    target: { label: '主队 对 客队', starts_at: targetTime, game_status: 'scheduled' },
  }
  const fetchMock = vi.fn((url: string) => {
    if (url.startsWith('/api/v1/sync-schedules')) return Promise.resolve(json({ revision: 1, items: [] }))
    if (url.startsWith('/api/v1/jobs?')) return Promise.resolve(json({ items: [job], window: {} }))
    if (url.startsWith('/api/v1/worker-status')) return Promise.resolve(json({ workers: [] }))
    if (url.startsWith('/api/v1/system/status')) return Promise.resolve(json({ configuration: null, database: { status: 'ok', checked_at: targetTime }, sources: [] }))
    if (url.startsWith('/api/v1/sync-runs?')) return Promise.resolve(json({ items: [] }))
    if (url.startsWith('/api/v1/audit-events?')) return Promise.resolve(json({ items: [] }))
    return Promise.resolve(json({}))
  })
  vi.stubGlobal('fetch', fetchMock)
  const view = mount(SystemPage, { global: { plugins: [router] } })
  await flushPromises()
  const urls = fetchMock.mock.calls.map(([url]) => String(url))
  const jobsUrl = new URL(urls.find(url => url.startsWith('/api/v1/jobs?'))!, 'http://localhost')
  const from = new Date(jobsUrl.searchParams.get('from')!).getTime()
  const to = new Date(jobsUrl.searchParams.get('to')!).getTime()
  expect((to - from) / 3600000).toBe(44)
  for (const prefix of ['/api/v1/sync-runs?', '/api/v1/audit-events?']) {
    const url = new URL(urls.find(value => value.startsWith(prefix))!, 'http://localhost')
    const start = new Date(url.searchParams.get('from')!).getTime()
    const end = new Date(url.searchParams.get('to')!).getTime()
    expect((end - start) / 3600000).toBe(24)
  }
  expect(view.text()).toContain('过去 20 小时至未来 24 小时')
  expect(view.text()).toContain('目标：主队 对 客队')
  expect(view.text()).toContain('连续异常/未决 3 次')
  view.unmount()
})

it('交易限额按北京时间 12:00~23:59 与 00:00~11:59 两个时段分别加载与保存', async () => {
  let savedPayload: unknown = null
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (url === '/api/v1/system/trade-limits') {
      if (init?.method === 'PUT') {
        savedPayload = JSON.parse(String(init.body))
        return Promise.resolve(json(savedPayload))
      }
      return Promise.resolve(
        json({
          order_limit_percent: '6',
          order_limit_floor_usd: '1',
          max_afternoon_usd: '50',
          max_morning_usd: '25',
          max_daily_usd: null,
        }),
      )
    }
    if (url.startsWith('/api/v1/sync-schedules')) return Promise.resolve(json({ revision: 1, items: [] }))
    if (url.startsWith('/api/v1/jobs?')) return Promise.resolve(json({ items: [], window: {} }))
    if (url.startsWith('/api/v1/worker-status')) return Promise.resolve(json({ workers: [] }))
    if (url.startsWith('/api/v1/system/status')) return Promise.resolve(json({ configuration: null, database: { status: 'ok', checked_at: new Date().toISOString() }, sources: [] }))
    if (url.startsWith('/api/v1/sync-runs?')) return Promise.resolve(json({ items: [] }))
    if (url.startsWith('/api/v1/audit-events?')) return Promise.resolve(json({ items: [] }))
    if (url.startsWith('/api/v1/system/football-display')) return Promise.resolve(json({ competition_ids: null, options: [] }))
    return Promise.resolve(json({}))
  })
  vi.stubGlobal('fetch', fetchMock)

  const view = mount(SystemPage, { global: { plugins: [router] } })
  await flushPromises()

  const afternoonInput = view.get('#trade-limit-afternoon')
  const morningInput = view.get('#trade-limit-morning')
  expect((afternoonInput.element as HTMLInputElement).value).toBe('50')
  expect((morningInput.element as HTMLInputElement).value).toBe('25')

  await afternoonInput.setValue('80')
  await morningInput.setValue('')
  await afternoonInput.trigger('submit')
  await view.findAll('form').find(f => f.text().includes('保存交易限额'))!.trigger('submit.prevent')
  await flushPromises()

  expect(savedPayload).toEqual({
    order_limit_percent: '6',
    order_limit_floor_usd: '1',
    max_afternoon_usd: '80',
    max_morning_usd: null,
  })
  expect(view.text()).toContain('交易限额已保存，下次提交时生效。')
  view.unmount()
})

it('系统管理按四行两列指定顺序排布 8 张卡片，且后台状态按钮位于卡片头部', async () => {
  const fetchMock = vi.fn((url: string) => {
    if (url.startsWith('/api/v1/sync-schedules')) return Promise.resolve(json({ revision: 1, items: [] }))
    if (url.startsWith('/api/v1/jobs?')) return Promise.resolve(json({ items: [], window: {} }))
    if (url.startsWith('/api/v1/worker-status')) return Promise.resolve(json({ workers: [] }))
    if (url.startsWith('/api/v1/system/status')) {
      return Promise.resolve(
        json({
          configuration: { football_key_configured: false, nba_key_configured: false, wallet_count: 1, combo_enabled: true },
          database: { status: 'ok', checked_at: new Date().toISOString() },
          sources: [],
        }),
      )
    }
    if (url.startsWith('/api/v1/sync-runs?')) return Promise.resolve(json({ items: [] }))
    if (url.startsWith('/api/v1/audit-events?')) return Promise.resolve(json({ items: [] }))
    if (url.startsWith('/api/v1/system/football-display')) return Promise.resolve(json({ competition_ids: null, options: [] }))
    if (url.startsWith('/api/v1/system/trade-limits')) {
      return Promise.resolve(json({ order_limit_percent: '6', order_limit_floor_usd: '1', max_afternoon_usd: null, max_morning_usd: null }))
    }
    return Promise.resolve(json({}))
  })
  vi.stubGlobal('fetch', fetchMock)

  const view = mount(SystemPage, { global: { plugins: [router] } })
  await flushPromises()

  const titles = view.findAll('.sys-grid > section h2').map(el => el.text())
  expect(titles).toEqual([
    '足球赛事显示',
    '交易限额',
    '每日同步计划',
    '服务配置状态',
    '后台状态',
    '同步日志',
    '任务状态',
    '审计记录',
  ])

  const workerCard = view.findAll('.sys-grid > section')[4]
  const headButtons = workerCard.findAll('.sys-card-head button').map(btn => btn.text())
  expect(headButtons).toEqual(['手动同步足球', '手动同步 NBA', '刷新状态'])
  // 头部操作栏位于 worker 心跳内容区之前
  const children = Array.from(workerCard.element.children)
  expect(children[0].classList.contains('sys-card-head')).toBe(true)

  view.unmount()
})
