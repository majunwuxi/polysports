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

it('支持在系统管理中配置发信服务、收件邮箱、保存设置及发送测试邮件', async () => {
  let savedPayload: unknown = null
  let testPayload: unknown = null

  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (url === '/api/v1/system/email-notification') {
      if (init?.method === 'PUT') {
        savedPayload = JSON.parse(String(init.body))
        return Promise.resolve(
          json({
            enabled: true,
            recipient_email: 'user@example.com',
            smtp_host: 'smtp.qq.com',
            smtp_port: 465,
            smtp_security: 'ssl',
            smtp_username: 'bot@qq.com',
            smtp_password_configured: true,
            from_email: '',
            from_name: 'PolySports',
            subject: '就在刚刚，我在polymarket投注了我关注的比赛赛事！',
          }),
        )
      }
      return Promise.resolve(
        json({
          enabled: false,
          recipient_email: '',
          smtp_host: '',
          smtp_port: 465,
          smtp_security: 'ssl',
          smtp_username: '',
          smtp_password_configured: false,
          from_email: '',
          from_name: 'PolySports',
          subject: '就在刚刚，我在polymarket投注了我关注的比赛赛事！',
        }),
      )
    }
    if (url === '/api/v1/system/email-notification/test' && init?.method === 'POST') {
      testPayload = JSON.parse(String(init.body))
      return Promise.resolve(json({ sent: true, recipient_email: 'user@example.com' }))
    }
    if (url.startsWith('/api/v1/sync-schedules')) return Promise.resolve(json({ revision: 1, items: [] }))
    if (url.startsWith('/api/v1/jobs?')) return Promise.resolve(json({ items: [], window: {} }))
    if (url.startsWith('/api/v1/worker-status')) return Promise.resolve(json({ workers: [] }))
    if (url.startsWith('/api/v1/system/status')) {
      return Promise.resolve(json({ configuration: null, database: { status: 'ok', checked_at: new Date().toISOString() }, sources: [] }))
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

  expect(view.text()).toContain('下单邮件通知')
  expect(view.text()).toContain('就在刚刚，我在polymarket投注了我关注的比赛赛事！')

  await view.get('#email-enabled').setValue(true)
  await view.get('#email-preset').setValue('qq')
  await view.get('#email-recipient').setValue('user@example.com')
  await view.get('#email-smtp-username').setValue('bot@qq.com')
  await view.get('#email-smtp-password').setValue('auth-code-123')

  expect((view.get('#email-smtp-host').element as HTMLInputElement).value).toBe('smtp.qq.com')
  expect((view.get('#email-smtp-port').element as HTMLInputElement).value).toBe('465')

  await view.findAll('form').find(f => f.text().includes('保存邮件设置'))!.trigger('submit.prevent')
  await flushPromises()

  expect(savedPayload).toEqual({
    enabled: true,
    recipient_email: 'user@example.com',
    smtp_host: 'smtp.qq.com',
    smtp_port: 465,
    smtp_security: 'ssl',
    smtp_username: 'bot@qq.com',
    smtp_password: 'auth-code-123',
    clear_smtp_password: false,
    from_email: null,
    from_name: 'PolySports',
  })
  expect(view.text()).toContain('下单邮件通知设置已保存。')
  expect((view.get('#email-smtp-password').element as HTMLInputElement).value).toBe('')

  await view.findAll('button').find(b => b.text() === '发送测试邮件')!.trigger('click')
  await flushPromises()

  expect(testPayload).toMatchObject({
    enabled: true,
    recipient_email: 'user@example.com',
    smtp_host: 'smtp.qq.com',
    smtp_port: 465,
    smtp_security: 'ssl',
    smtp_username: 'bot@qq.com',
    smtp_password: null,
  })
  expect(view.text()).toContain('测试邮件已发送至 user@example.com。')
  view.unmount()
})
