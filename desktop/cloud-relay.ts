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

// A chat without a project still has a runtime cwd. Only an explicitly
// selected virtual workspace is a valid repository for the managed Git API.
export function outsideCloudWorkspace(path: string): boolean {
  return nativeManagement() &&
    (!/^\/workspace(?:\/|$)/.test(path) || path.includes('\\') || path.split('/').includes('..'))
}

// An image/file chip is not an authorization to upload local bytes to the
// agent. The user's unsent text and chips must remain editable on refusal.
export function cloudAttachmentWarning(items: readonly { kind: string; path?: string }[]): string | null {
  if (!restrictedCloudRelay()) return null
  if (items.some(item => item.kind === 'image')) {
    return '当前云端会话暂不支持图片。请移除图片后发送，文字已保留。'
  }
  if (items.some(item => item.kind === 'file' && item.path)) {
    return '请先在云端工作区上传文件，再在会话中说明要处理的文件。文字已保留。'
  }
  return null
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
