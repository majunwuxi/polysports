export const BEIJING_OFFSET_MS = 8 * 3600 * 1000
export const DEFAULT_WINDOW_MINUTES = 80

export function toBeijingInputValue(date: Date): string {
  const shifted = new Date(date.getTime() + BEIJING_OFFSET_MS)
  const year = shifted.getUTCFullYear()
  const month = String(shifted.getUTCMonth() + 1).padStart(2, '0')
  const day = String(shifted.getUTCDate()).padStart(2, '0')
  const hours = String(shifted.getUTCHours()).padStart(2, '0')
  const minutes = String(shifted.getUTCMinutes()).padStart(2, '0')
  return `${year}-${month}-${day}T${hours}:${minutes}`
}

export function parseBeijingInputValue(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return null
  const parsed = new Date(`${value}:00+08:00`)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

export function defaultQuickComboWindow(now = new Date()): { start: string; end: string } {
  const nextHourMs = (Math.floor(now.getTime() / 3600_000) + 1) * 3600_000
  const startDate = new Date(nextHourMs)
  const endDate = new Date(nextHourMs + DEFAULT_WINDOW_MINUTES * 60_000)
  return {
    start: toBeijingInputValue(startDate),
    end: toBeijingInputValue(endDate),
  }
}

export function addMinutesBeijing(startValue: string, minutes = DEFAULT_WINDOW_MINUTES): string | null {
  const startDate = parseBeijingInputValue(startValue)
  if (!startDate) return null
  return toBeijingInputValue(new Date(startDate.getTime() + minutes * 60_000))
}
