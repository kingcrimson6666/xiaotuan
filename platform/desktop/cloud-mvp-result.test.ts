import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toolOnlyNotice } from './cloud-mvp-result'

describe('restricted result display', () => {
  const call = '<｜｜DSML｜｜ calls><｜｜DSML｜｜invoke name="todo"></｜｜DSML｜｜invoke></｜｜DSML｜｜ calls>'
  beforeEach(() => { vi.stubGlobal('window', { personalAgentCloud: { restrictedRelay: true } }) })
  afterEach(() => { vi.unstubAllGlobals() })
  it('never presents isolated markup as an action receipt', () => {
    expect(toolOnlyNotice(call)).toContain('没有可确认')
    expect(toolOnlyNotice(' <|DSML|function_calls>')).toBeUndefined()
    expect(toolOnlyNotice(' <|DSML|function_calls>', true)).toContain('没有可确认')
  })
  it('preserves examples, user-facing text and ordinary replies', () => {
    for (const text of ['说明 ' + call, '```xml\n' + call, call + '\n执行结果见下文', '已记录']) {
      expect(toolOnlyNotice(text)).toBeUndefined()
    }
  })
  it('leaves other desktops unchanged', () => {
    vi.stubGlobal('window', {})
    expect(toolOnlyNotice(call)).toBeUndefined()
  })
})
