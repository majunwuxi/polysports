export const COMBO_DRAFT_KEY = 'polysports_combo_legs'
export const COMBO_DRAFT_EVENT = 'polysports:combo-draft-changed'

export function notifyComboDraftChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(COMBO_DRAFT_EVENT))
  }
}

export function readComboDraftCount(): number {
  try {
    const raw = JSON.parse(localStorage.getItem(COMBO_DRAFT_KEY) || '[]')
    return Array.isArray(raw) ? raw.length : 0
  } catch {
    return 0
  }
}
