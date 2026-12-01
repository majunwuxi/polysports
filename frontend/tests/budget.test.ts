import { describe, expect, it } from 'vitest'
import { computeAutoBudget, trimDecimal } from '../src/utils/budget'

describe('自动预算计算工具', () => {
  it('按可用余额百分比计算并向下取两位小数', () => {
    expect(computeAutoBudget({ balance: '100', percent: '6', floor: '1' })).toBe('6')
    expect(computeAutoBudget({ balance: '250.5', percent: '6', floor: '1' })).toBe('15.03')
    expect(computeAutoBudget({ balance: '123.45', percent: '6', floor: '1' })).toBe('7.4')
  })

  it('低于最低值时按最低值计算，但不超过可用余额', () => {
    expect(computeAutoBudget({ balance: '10', percent: '6', floor: '1' })).toBe('1')
    expect(computeAutoBudget({ balance: '0.5', percent: '6', floor: '1' })).toBe('0.5')
  })

  it('同时受本时段剩余买入额度约束', () => {
    expect(computeAutoBudget({ balance: '1000', percent: '6', floor: '1', remaining: '10.644400000000000000' })).toBe('10.64')
    expect(computeAutoBudget({ balance: '1000', percent: '6', floor: '1', remaining: '0' })).toBe('')
  })

  it('未开启比例上限或余额缺失时返回空字符串', () => {
    expect(computeAutoBudget({ balance: '100', percent: null, floor: '1' })).toBe('')
    expect(computeAutoBudget({ balance: null, percent: '6', floor: '1' })).toBe('')
  })

  it('清理多余尾部零', () => {
    expect(trimDecimal('10.644400000000000000')).toBe('10.6444')
    expect(trimDecimal('20.0000')).toBe('20')
  })
})
