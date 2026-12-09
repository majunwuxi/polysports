import { mount, flushPromises } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import Orders from '../src/views/Orders.vue'
import { session } from '../src/auth'

const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response
const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: Orders }] })

const singleOrder = {
  id: 'single-1',
  side: 'BUY',
  state: 'filled',
  limit_price: '0.5',
  size: '10',
  matched_size: '10',
  home: '主队',
  away: '客队',
  game_id: 'game-1',
  market_link_id: 'link-1',
  outcome_id: 'out-1',
  market_question: '主队胜',
  outcome_label: 'Yes',
  email_sent: false,
}

const comboUnsent = {
  id: 'combo-1',
  state: 'confirmed',
  direction: 'BUY',
  quantity: '1.270891',
  external_rfq_id: 'rfq-1',
  leg_count: 2,
  judged_legs: 0,
  by_score: null,
  email_sent: false,
  buy_summary: { size: '2.345699', price: '0.541796', cost: '1.270891', basis: 'combo_fill', estimated: false },
  legs: [
    { outcome_id: 'o1', home: '孟菲斯灰熊', away: '圣安东尼奥马刺', market_question: 'Spurs vs. Grizzlies', outcome_label: 'Spurs' },
  ],
}

const comboAlreadySent = {
  ...comboUnsent,
  id: 'combo-2',
  external_rfq_id: 'rfq-2',
  email_sent: true,
}

beforeEach(async () => {
  session.username = 'mock-admin'
  session.csrf = 'mock-csrf'
  await router.push('/')
  await router.isReady()
})
afterEach(() => vi.unstubAllGlobals())

it('交易记录卡片支持手动发送邮件，发送成功后按钮变为灰色禁用状态', async () => {
  const postedUrls: string[] = []
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (url.startsWith('/api/v1/trade-intents?')) {
      return Promise.resolve(json({ data: { items: [singleOrder], next_cursor: null, external_sync: [] } }))
    }
    if (url.startsWith('/api/v1/combo-rfqs?')) {
      return Promise.resolve(json({ data: { items: [comboUnsent, comboAlreadySent], next_cursor: null } }))
    }
    if (url.startsWith('/api/v1/wallet-combo-activity')) {
      return Promise.resolve(json({ data: { items: [], more: false } }))
    }
    if (url.startsWith('/api/v1/redemptions/eligibility')) {
      return Promise.resolve(json({ data: { items: [], execution_enabled: false } }))
    }
    if (url.endsWith('/send-email') && init?.method === 'POST') {
      postedUrls.push(url)
      return Promise.resolve(json({ data: { sent: true, recipient_email: 'user@example.com' } }))
    }
    return Promise.resolve(json({ data: {} }))
  })
  vi.stubGlobal('fetch', fetchMock)

  const view = mount(Orders, { global: { plugins: [router] } })
  await flushPromises()

  const singleCard = view.get('#trade-single-1')
  const singleBtn = singleCard.findAll('button').find(b => b.text() === '发送邮件')!
  expect(singleBtn.attributes('disabled')).toBeUndefined()

  const sentComboCard = view.get('#trade-combo-2')
  const preSentBtn = sentComboCard.findAll('button').find(b => b.text() === '已发送邮件')!
  expect(preSentBtn.attributes('disabled')).toBeDefined()
  expect(preSentBtn.classes()).toContain('email-sent-btn')

  await singleBtn.trigger('click')
  await flushPromises()

  expect(postedUrls).toContain('/api/v1/trade-intents/single-1/send-email')
  const singleBtnAfter = singleCard.findAll('button').find(b => b.text() === '已发送邮件')!
  expect(singleBtnAfter.attributes('disabled')).toBeDefined()
  expect(singleBtnAfter.classes()).toContain('email-sent-btn')
  expect(view.text()).toContain('订单邮件已发送至 user@example.com。')

  const comboCard = view.get('#trade-combo-1')
  const comboBtn = comboCard.findAll('button').find(b => b.text() === '发送邮件')!
  await comboBtn.trigger('click')
  await flushPromises()

  expect(postedUrls).toContain('/api/v1/combo-rfqs/combo-1/send-email')
  const comboBtnAfter = comboCard.findAll('button').find(b => b.text() === '已发送邮件')!
  expect(comboBtnAfter.attributes('disabled')).toBeDefined()
  expect(comboBtnAfter.classes()).toContain('email-sent-btn')

  view.unmount()
})
