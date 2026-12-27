// Composer text only. Booking drafts, account credentials, and chat responses never go here.
const prefix = 'ra:unsent:'
const lifetime = 30 * 60 * 1000
const fallback = new Map<string, string>()

export function readTab(key: string): string | null {
  if (fallback.has(key)) return fallback.get(key)!
  try { return sessionStorage.getItem(key) } catch { return null }
}

export function writeTab(key: string, value: string | null) {
  fallback.delete(key)
  try {
    if (value === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, value)
  } catch {
    // Keep the current tab usable when storage is disabled or full.
    if (value !== null) fallback.set(key, value)
    try { sessionStorage.removeItem(key) } catch { /* disabled */ }
  }
}

export function draftKey(account: string, profile: string, sid?: string) {
  return prefix + encodeURIComponent(account) + ':' + profile + ':' + (sid || 'new')
}

export function saveDraft(key: string, text: string, turnId?: string) {
  writeTab(key, text ? JSON.stringify({ text, turnId, expiresAt: Date.now() + lifetime }) : null)
}

export function readDraft(key: string): { text: string; turnId?: string } | undefined {
  const raw = readTab(key)
  if (raw === null) return
  try {
    const { text, expiresAt, turnId } = JSON.parse(raw)
    const remaining = expiresAt - Date.now()
    if (typeof text === 'string' && text.length > 0 && text.length <= 500 &&
        Number.isSafeInteger(expiresAt) && remaining > 0 && remaining <= lifetime &&
        (turnId === undefined || (typeof turnId === 'string' &&
          /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(turnId)))) {
      return { text, turnId }
    }
  } catch { /* Expired or malformed entries are discarded below. */ }
  writeTab(key, null)
}

/** Called on startup, logout and account switches, including outside the assistant route. */
export function pruneDrafts(account?: string) {
  const keys = new Set(fallback.keys())
  try {
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i)
      if (key) keys.add(key)
    }
  } catch { /* disabled */ }
  const keep = account && prefix + encodeURIComponent(account) + ':'
  for (const key of keys) {
    if (!key.startsWith(prefix)) continue
    if (!keep || !key.startsWith(keep)) writeTab(key, null)
    else readDraft(key)
  }
}
