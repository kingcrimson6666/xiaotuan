// Chat uses the restricted protocol on every release. Management is a separate
// device-bound capability and never changes the default chat permissions.
export function restrictedCloudRelay(): boolean {
  if (typeof window === 'undefined') return false
  const bridge = (window as Window & { personalAgentCloud?: { restrictedRelay?: boolean } }).personalAgentCloud
  return bridge?.restrictedRelay === true
}

export function nativeManagement(): boolean {
  if (!restrictedCloudRelay()) return false
  const bridge = (window as Window & { personalAgentCloud?: { nativeManagement?: boolean } }).personalAgentCloud
  return bridge?.nativeManagement === true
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
