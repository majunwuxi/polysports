/**
 * 根据钱包当前可用余额、单笔比例/最低值及本时段剩余额度，计算建议自动填入的最高预算（pUSD）。
 * 向下取两位小数（截断），确保自动填入值绝不因浮点四舍五入超过后端风控上限。
 */
export function trimDecimal(value: unknown): string {
  if (value == null) return ''
  const s = String(value).trim()
  if (!s || !/^-?\d+(?:\.\d+)?$/.test(s)) return s
  return s.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')
}

export function computeAutoBudget(params: {
  balance?: string | number | null
  percent?: string | number | null
  floor?: string | number | null
  remaining?: string | number | null
}): string {
  const balance = Number(params.balance)
  const percent = Number(params.percent)
  const floor = params.floor == null || params.floor === '' ? 0 : Number(params.floor)
  if (!Number.isFinite(balance) || balance <= 0) return ''
  if (!Number.isFinite(percent) || percent <= 0) return ''
  if (!Number.isFinite(floor) || floor < 0) return ''

  let ceiling = Math.min(balance, Math.max(floor, (balance * percent) / 100))
  if (params.remaining != null && params.remaining !== '') {
    const remaining = Number(params.remaining)
    if (Number.isFinite(remaining) && remaining >= 0) {
      ceiling = Math.min(ceiling, remaining)
    }
  }
  if (!Number.isFinite(ceiling) || ceiling <= 0) return ''

  // 向下截断到两位小数（加上极小 epsilon 消除如 0.06 * 100 = 5.999999999999999 的 IEEE-754 误差）
  const floored = Math.floor(ceiling * 100 + 1e-9) / 100
  if (floored <= 0) return ''
  return trimDecimal(floored.toFixed(2))
}
