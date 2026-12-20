import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import { Input } from '@/components/ui/input'
import { Moon, Sun } from '@/lib/icons'
import type { Act, Snapshot } from './cloud-assistant-model'

const schedules = [
  { key: 'day', label: '早报时间', icon: Sun, choices: ['08:00', '09:00', '10:00'] },
  { key: 'evening', label: '晚报时间', icon: Moon, choices: ['17:00', '18:00', '19:00'] }
]
const modes = [
  { id: 'quiet', label: '安静', icon: 'bell-slash', hint: '保留约好的提醒，减少主动建议。' },
  { id: 'secretary', label: '秘书', icon: 'calendar', hint: '有多条相关线索时，再建议跟进。' },
  { id: 'active', label: '主动', icon: 'sparkle', hint: '发现可跟进的线索时，尽早询问。' }
]
const modeName = (id: string) => modes.find(m => m.id === id)?.label ?? id
const minutes = (s: string) => Number(s.slice(0, 2)) * 60 + Number(s.slice(3))
interface RulesProps { settings: Snapshot['settings']; act: Act }

function QuietHours({ settings, act }: RulesProps) {
  const { quiet_start, quiet_end, daily_limit } = settings
  const [editing, setEditing] = useState(false)
  if (!quiet_start || !quiet_end || daily_limit == null) return null
  const start = minutes(quiet_start)
  const end = minutes(quiet_end)
  const blocks = start > end ? [[0, end], [start, 1440]] : [[start, end]]
  return <section className="pa-quiet">
    <div className="pa-line-title">
      <h2>安静时段</h2>
      {!editing && <Button size="sm" variant="outline" onClick={() => setEditing(true)}>调整时段与上限</Button>}
    </div>
    <div className="pa-quiet-view">
      <div><strong>{start === end ? '未设置' : quiet_start + ' – ' + (start > end ? '次日 ' : '') + quiet_end}</strong>
        <span>主动提醒每天最多 {daily_limit} 次</span></div>
      <div className="pa-hour-line" aria-hidden="true">
        {blocks.map(([a, b]) => <span key={a} style={{ left: a / 14.4 + '%', width: (b - a) / 14.4 + '%' }} />)}
      </div>
      <div className="pa-hour-ticks" aria-hidden="true">{['00', '06', '12', '18', '24'].map(t => <span key={t}>{t}</span>)}</div>
    </div>
    {editing && <form className="pa-quiet-editor" onSubmit={async e => {
      e.preventDefault()
      const fields = new FormData(e.currentTarget)
      if (await act('settings', undefined, { quiet_start: String(fields.get('from')), quiet_end: String(fields.get('to')),
        daily_limit: Number(fields.get('limit')) })) setEditing(false)
    }}>
      <label>开始时间<Input type="time" name="from" required defaultValue={quiet_start} /></label>
      <label>结束时间<Input type="time" name="to" required defaultValue={quiet_end} /></label>
      <label>每日主动提醒上限<Input type="number" name="limit" min="0" max="100" required defaultValue={daily_limit} /></label>
      <div className="pa-flexline">
        <Button size="sm" type="submit">保存设置</Button>
        <Button size="sm" variant="ghost" type="button" onClick={() => setEditing(false)}>取消</Button>
      </div>
      <small>开始和结束相同表示不设安静时段。上限为 0 时，主动提醒只在事项中显示。</small>
    </form>}
  </section>
}

export function BriefSchedules({ schedule, act }: { schedule: Snapshot['schedule']; act: Act }) {
  return <div className="pa-schedule">
    {schedules.map(({ key, label, choices, icon: Icon }) => {
      const value = schedule?.[key] || ''
      return <label key={key}>
        <Icon aria-hidden="true" size={17} /><span>{label}</span>
        <select className="pa-pick" value={value} onChange={e => void act('settings', undefined, { [key]: e.target.value })}>
          <option value="">关闭</option>
          {[...new Set([...choices, value])].filter(Boolean).map(t => <option key={t}>{t}</option>)}
        </select>
      </label>
    })}
  </div>
}

export function ReminderSettings({ state, act }: { state: Snapshot; act: Act }) {
  const { settings, schedule, usage } = state
  return <div className="pa-ready pa-reminder-settings">
    <section className="pa-modes">
      <h2>提醒频率</h2>
      <div className="pa-mode-options" role="group" aria-label="提醒频率">
        {modes.map(m => {
          const checked = settings.mode === m.id
          return <button type="button" key={m.id} aria-pressed={checked}
            onClick={() => { if (!checked) void act('settings', undefined, { mode: m.id }) }}>
            <span className="pa-mode-name"><Codicon name={m.icon} size={17} />{m.label}
              {checked && <Codicon name="pass-filled" size={15} />}</span>
            <span>{m.hint}</span>
          </button>
        })}
      </div>
      {(settings.work_mode || settings.life_mode) && <p className="pa-meta">
        单独设置的场景优先。{settings.work_mode && '工作采用' + modeName(settings.work_mode) + '模式。'}
        {settings.life_mode && '生活采用' + modeName(settings.life_mode) + '模式。'}
      </p>}
    </section>
    <div className="pa-settings-grid">
      <div>
        <QuietHours settings={settings} act={act} />
        <section>
          <h2>定时简报</h2>
          <p className="pa-meta">早报和晚报按北京时间在应用内生成。</p>
          <BriefSchedules schedule={schedule} act={act} />
        </section>
      </div>
      {usage && <aside className="pa-usage">
        <h2><Codicon name="pulse" />今日后台用量</h2>
        <p><strong>{usage.tokens.toLocaleString('zh-CN')}</strong>{usage.limit > 0 && ' / ' + usage.limit.toLocaleString('zh-CN')} tokens</p>
        {usage.limit > 0 && <progress aria-label="今日后台用量" value={usage.tokens} max={usage.limit} />}
        <dl className="pa-facts">
          {usage.requests != null && <><dt>后台请求</dt><dd>{usage.requests} 次</dd></>}
          {usage.cost_micros === null && <><dt>费用</dt><dd>未知</dd></>}
          {!!usage.reserved && <><dt>已预留</dt><dd>{usage.reserved} tokens</dd></>}
          {!!usage.uncertain && <><dt>待核对</dt><dd>{usage.uncertain} tokens</dd></>}
        </dl>
      </aside>}
    </div>
  </div>
}
