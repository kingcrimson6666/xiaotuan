import { restrictedCloudRelay } from './cloud-relay'

// Display only. A tool-call fragment is not evidence that any action ran.
// This is called only for assistant text, never for instructions or the stored history.
const start = /^\s*<[｜|]{1,2}DSML[｜|]{1,2}\s*(?:calls|function_calls|invoke)\b/i
const end = /<\/[｜|]{1,2}DSML[｜|]{1,2}\s*(?:calls|function_calls|invoke)\s*>/i

export function toolOnlyNotice(text: string, preview = false) {
  if (!restrictedCloudRelay() || !start.test(text)) return
  const closing = text.match(/<\/[｜|]{1,2}DSML[｜|]{1,2}\s*(?:calls|function_calls)\s*>/i)
  const match = closing ?? text.match(end)
  if (!match && !preview) return
  if (match && text.slice((match.index ?? 0) + match[0].length).trim()) return
  return '这条回复没有可确认的执行结果。请在「事项与目标」或「审批与活动」中核对。'
}
