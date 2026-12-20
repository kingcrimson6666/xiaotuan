// Only the dedicated build is fronted by the restricted relay. It provides
// transcripts on session.resume, but no configuration or session REST API.
export function restrictedCloudRelay(): boolean {
  if (typeof window === 'undefined') return false
  const bridge = (window as Window & { personalAgentCloud?: { restrictedRelay?: boolean } }).personalAgentCloud
  return bridge?.restrictedRelay === true
}

const localeKey = 'personal-agent.joint.display.language'

export function localDisplayConfig() {
  let language = 'zh'
  try {
    language = window.localStorage.getItem(localeKey) || language
  } catch {
    // A read-only profile can still use the default language.
  }
  return { display: { language } }
}

export function saveLocalLanguage(language: unknown) {
  if (typeof language !== 'string' || !language.trim()) return { ok: false }
  try {
    window.localStorage.setItem(localeKey, language)
    return { ok: true }
  } catch {
    return { ok: false }
  }
}
