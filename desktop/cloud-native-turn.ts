import { api, type Bindings } from './cloud-api'

const revoke =
  /停止|取消|暂停|撤销|撤回|忘掉|忘记|遗忘|别再|不要再|不再|不记|别记|不要记|删除|改期|推迟|延后|完成了|已交付|\b(stop|cancel|forget|pause|revoke|snooze)\b/i
const credential =
  /(?:password|passwd|secret|token|api[-_ ]?key|密码|口令|密钥|验证码)\s*[:=：是]?\s*\S{4,}|Bearer\s+\S+|sk-[\w-]{12,}|BEGIN [\w ]*PRIVATE KEY/i

export async function nativeCommand(
  action: 'native_turn' | 'native_control',
  stored: string | undefined | null,
  id: string,
  text: string
) {
  if (!stored || !id || !text.trim() || !('personalAgentCloud' in window)) return
  if (action === 'native_control' && !revoke.test(text)) return
  if (credential.test(text)) {
    if (action === 'native_control') throw new Error('请从事项或记忆页直接操作，或移除敏感信息后重试。')
    return
  }
  const { bindings } = await api<{ bindings: Bindings }>('native/bindings')
  const cid = Object.keys(bindings).find((key) => bindings[key] === stored)
  if (!cid) {
    if (action === 'native_control') throw new Error('原会话尚未完成绑定，请在事项页直接暂停或停止。')
    return
  }
  await api('assistant/commands', {
    action,
    target_id: cid,
    command_id: action + '-' + id,
    payload: { text, stored_id: stored, submission_id: id }
  })
}
