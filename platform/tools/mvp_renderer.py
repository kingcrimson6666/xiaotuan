"""Prepare a new Xiaotuan renderer from a pinned, clean or prepatched Hermes Desktop tree."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def signature():
    files = [ROOT / 'desktop/renderer-entry.patch', ROOT / 'static/transfer.js',
             ROOT / 'static/style.css', Path(__file__).resolve(),
             ROOT / 'desktop/xiaotuan.patch', ROOT / 'desktop/brand/xiaotuan.png',
             ROOT / 'desktop/brand/xiaotuan.ico']
    files.extend(f for f in (ROOT / 'desktop').glob('cloud-*') if f.suffix in ('.css', '.tsx', '.ts'))
    files.extend((ROOT / 'platform/desktop').glob('cloud-mvp-result*.ts'))
    return {f.relative_to(ROOT).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(files)}


def isolated_git(folder):
    # Inside an upstream checkout git apply would otherwise be relative to the
    # enclosing worktree and could silently skip files in our staged sibling.
    env = {k: v for k, v in os.environ.items() if k not in
           {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"}}
    env["GIT_CEILING_DIRECTORIES"] = str(folder.resolve().parent)
    return env


def ensure_patch(folder):
    # Older PA trees lack the native Markdown fix. Complete missing hunks in
    # the isolated copy, then verify the entire overlay before MVP transforms.
    patch = ROOT / 'desktop/renderer-entry.patch'
    def apply(*args):
        return subprocess.run(['git', 'apply', '-p3', *args, str(patch)], cwd=folder,
                              capture_output=True, env=isolated_git(folder), timeout=30).returncode == 0
    if apply('--check') and not apply():
        raise ValueError('failed to apply the upstream renderer patch')
    if not apply('--reverse', '--check'):
        for file in ('markdown-text.tsx', 'markdown-text.bare-url.test.tsx'):
            only = '--include=src/components/assistant-ui/' + file
            if not apply('--reverse', '--check', only) and not apply(only):
                raise ValueError('incompatible native link renderer')
    if not apply('--reverse', '--check'):
        raise ValueError('incomplete Personal Agent desktop patch')
    code = (folder/'src/components/assistant-ui/markdown-text.tsx').read_text(encoding='utf-8')
    if 'splitBareSource(text, target)' not in code:
        raise ValueError('missing Chinese source link protection')


def prepare(source: Path, output: Path) -> None:
    source, output = source.resolve(), output.resolve()
    if not (source / "src/main.tsx").is_file() or not (source / "package.json").is_file():
        raise ValueError("expected the Hermes apps/desktop source directory")
    if output.parent != source.parent or output.exists():
        raise ValueError('supply a new sibling directory of the desktop source')
    shutil.copytree(source, output, ignore=shutil.ignore_patterns(
        'node_modules', 'pa-notice-*', 'dist', 'release', '.git'))
    ensure_patch(output)
    src = output / 'src'
    repo = Path(__file__).resolve().parents[2]
    for item in (repo / 'desktop').glob('cloud-*'):
        if item.suffix in ('.css', '.ts', '.tsx'):
            shutil.copyfile(item, src / 'app' / item.name)
    shutil.copyfile(repo / "static/transfer.js", src / "app/cloud-transfer.js")
    shared = (repo / "static/style.css").read_text(encoding="utf-8").split("/* Shared workspace picker */",1)[1]
    with (src / "app/cloud-workspace.css").open("a",encoding="utf-8",newline="\n") as target:
        target.write(shared)
    sentence = "  it('shows the full URL text for a bare autolink', () => {"
    regression = """  it('separates both source URLs from a Chinese report and its final period', () => {
    const answer = 'Example Domain（https://example.com/）用于在文档和示例中引用域名而无需事先获得许可；它本身不是服务，不应将其用于测试和监控。\\n\\n报告已保存为 进度核对.md，其中包含合计数与完整的来源链接 https://example.com/。'
    const { container } = render(<MarkdownTextContent isRunning={false} text={answer} />)
    const links = screen.getAllByRole('link')
    expect(links.map(node => node.getAttribute('href'))).toEqual(['https://example.com/', 'https://example.com/'])
    expect(links.map(node => node.textContent)).toEqual(['https://example.com/', 'https://example.com/'])
    expect(container.textContent).toContain('）用于在文档和示例')
    expect(container.textContent).toContain('https://example.com/。')
  })

"""

    def change(file: str, before: str, after: str) -> None:
        path = src / file
        content = path.read_text(encoding='utf-8')
        if content.count(before) != 1:
            raise ValueError(f'unexpected content in {file}, update the renderer overlay')
        path.write_text(content.replace(before, after), encoding='utf-8', newline='\n')

    change('components/assistant-ui/markdown-text.bare-url.test.tsx', sentence, regression + sentence)

    def include(file: str, line: str, name: str) -> None:
        change(file, line, f"import {{ {name} }} from '@/app/cloud-relay'\n" + line)

    # Hermes' /messages/around accepts a prompt ID, never an answer ID.
    # Keep the exact row for mounting. Resolve a separate page anchor with
    # the native timeline and the same owner/profile as the selected view.
    thread = 'components/assistant-ui/thread/'
    line = 'export interface TimelineRevealRequest {\n  id: string'
    change(thread+'timeline-data.ts', line, line+'\n  answerRow?: boolean')
    line = 'revealRow?: (rowId: number, signal: AbortSignal)'
    change(thread+'transcript-window.tsx', line,
           'revealRow?: (rowId: number, signal: AbortSignal, answerRow?: boolean)')
    reveal = thread+'use-timeline-reveal.ts'
    line = '          !latest.current.groups.some(group => group.id === id) &&'
    change(reveal, line, """          !(request.answerRow && loaded && latest.current.history.currentMessages.includes(loaded)) &&
""" + line)
    change(reveal, 'await latest.current.history.revealRow(rowId, controller.signal)',
           'await latest.current.history.revealRow(rowId, controller.signal, request.answerRow)')
    history = 'app/chat/history-window.ts'
    change(history, '  signal: AbortSignal\n): Promise<HistoryPage> {',
           '  signal: AbortSignal,\n  answerRow = false\n): Promise<HistoryPage> {')
    line = '  const query = new URLSearchParams({ row_id: String(rowId), limit: String(HISTORY_WINDOW_LIMIT) })'
    change(history, line, """  const pageRowId = answerRow ? await previousPromptRowId(storedId, scope, rowId) : rowId
  signal.throwIfAborted()
  if (pageRowId === null) throw new Error('No prompt for the selected answer.')
  const query = new URLSearchParams({ row_id: String(pageRowId), limit: String(HISTORY_WINDOW_LIMIT) })""")
    change(history, 'async (rowId: number, signal: AbortSignal): Promise<string | null> => {',
           'async (rowId: number, signal: AbortSignal, answerRow = false): Promise<string | null> => {')
    change(history, 'fetchHistoryWindow(captured.storedId, rowId, captured.scope, controller.signal),',
           'fetchHistoryWindow(captured.storedId, rowId, captured.scope, controller.signal, answerRow),')

    # Restricted Connector sessions do not expose repository or migration APIs.
    view = "app/chat/index.tsx"
    anchor = "import { useSessionView } from './session-view'"
    change(view, anchor, anchor + """
import { useNativeWorkFile } from '../cloud-files'
import { nativeManagement } from '../cloud-relay'
import { CloudModelPicker } from '../cloud-model-picker'""")
    anchor = '  const setupChat = useSetupChatView()'
    change(view, anchor, '  const workFile = useNativeWorkFile(storedId, activeSessionId)\n' + anchor)
    # Keep the file controls inside the measured native composer, including
    # when the composer is detached from its pane or wraps on a narrow display.
    anchor = '              <ChatBar\n'
    # A resumed session can paint its transcript before it has a native model.
    # The shared toolbar works even when Hermes folds its own model controls.
    change(view, anchor, anchor + """                workControls={nativeManagement() && !setupChat ? (
                  <div className="pa-work-controls">
                    {workFile.controls}
                    <CloudModelPicker disabled={!gatewayOpen} />
                  </div>
                ) : workFile.controls}
""")
    change('app/chat/composer/types.ts', 'export interface ChatBarProps {',
           'export interface ChatBarProps {\n  workControls?: ReactNode')
    bar = 'app/chat/composer/index.tsx'
    change(bar, 'export function ChatBar({', 'export function ChatBar({\n  workControls,')
    anchor = '                  <ContribSlot area={COMPOSER_AREAS.bottom} />'
    change(bar, anchor, '                  {workControls}\n' + anchor)
    change(view, '                onSubmit={onSubmit}', '                onSubmit={workFile.send || onSubmit}')
    git = 'lib/desktop-git.ts'
    include(git, "import { hermesApi } from '@/hermes'", 'restrictedCloudRelay')
    change(git, "if (typeof window === 'undefined') {",
           "if (typeof window === 'undefined' || restrictedCloudRelay()) {")
    backfill = 'lib/legacy-session-owner-backfill.ts'
    include(backfill, "import { isMissingRestEndpoint, isOfflineMaintenance } from '@/lib/gateway-rpc'",
            'restrictedCloudRelay')
    start = 'export function maybeBackfillLegacySessionOwners(): void {'
    change(backfill, start, start + '\n  if (restrictedCloudRelay()) return\n')

    # Only one cloud profile is available, and source filter parameters are not
    # on the relay allowlist. The dedicated edition must not issue three copies.
    sessions='api/sessions.ts'
    anchor="import { isMissingRestEndpoint, isUnroutedRestPath } from '@/lib/gateway-rpc'"
    change(sessions, anchor, """import { readCloudSidebar } from '@/app/cloud-sidebar'
import { restrictedCloudRelay } from '@/app/cloud-relay'
""" + anchor)
    anchor='export async function listSidebarSessions(req: SidebarSessionsRequest): Promise<SidebarSessionsResponse> {'
    change(sessions, anchor, anchor+"""
  if (restrictedCloudRelay()) {
    return readCloudSidebar(req, limit => listAllProfileSessions(limit, 1, 'exclude', 'recent', req.recentsProfile))
  }
""")
    # Report background failures through the existing notification center.
    # Leave all awaited reads, access denials, and writes on their original path.
    for file,count in [('app/contrib/hooks/use-desktop-integrations.ts',1),
                       ('app/contrib/hooks/use-background-sync.ts',2),
                       ('app/session/hooks/use-session-list-actions.ts',2)]:
        path=src/file
        contents=path.read_text(encoding='utf8')
        marker="void refreshSessions()"
        if contents.count(marker)!=count or 'import { notifyError }' in contents:
            raise ValueError('unexpected session refresh path')
        contents="import { notifyError } from '@/store/notifications'\n"+contents.replace(
            marker,"void Promise.resolve(refreshSessions()).catch(error => notifyError(error, '刷新会话列表'))")
        path.write_text(contents,encoding='utf8',newline='\n')

    # A main dispatch mounts status, routing, actions and links even for a
    # one-line message. Use smaller native pages, retaining scrollback and
    # bring-earlier-into-view handling. Leave child transcript budgets alone.
    thread = 'components/assistant-ui/thread/list.tsx'
    budget = "transcriptPaneBudget(mountedPanes, paneLifecycle === 'hot-hidden')"
    change(thread, 'const paneBudget = ' + budget,
           'const paneBudget = Math.min(nativeCloudResults ? Infinity : 40, ' + budget + ')')

    # Only replace visible tool-only artifacts in the restricted renderer.
    templates = Path(__file__).resolve().parents[1] / 'desktop'
    for name in ('cloud-mvp-result.ts', 'cloud-mvp-result.test.ts'):
        shutil.copyfile(templates / name, src / 'app' / name)
    workspace = 'app/cloud-workspace.tsx'
    helper = "import { toolOnlyNotice } from '@/app/cloud-mvp-result'\n"
    line = "import { ChatBar } from '@/app/chat/composer'"
    change(workspace, line, helper + line)
    start = 'function resultPreview(text: string) {'
    change(workspace, start, start + '\n  const notice = toolOnlyNotice(text, true)\n  if (notice) return notice')
    native = 'components/assistant-ui/thread/message-parts.tsx'
    line = "import { MarkdownText, MarkdownTextContent } from '@/components/assistant-ui/markdown-text'"
    change(native, line, helper + line)
    line = '  const { text } = useMessagePartText()'
    change(native, line, line + '\n  const notice = toolOnlyNotice(text)')
    change(native, '      <MarkdownText />', '      {notice ? <p>{notice}</p> : <MarkdownText />}')

    line = "  it('uses Electron git locally', async () => {"
    change('lib/desktop-git.test.ts', line, """  it('does not call Git on either host through a restricted relay', () => {
    vi.stubGlobal('window', { personalAgentCloud: { restrictedRelay: true }, hermesDesktop: { api, git: localGit } })
    for (const mode of ['local', 'remote']) {
      $connection.set({ mode } as never)
      expect(desktopGit()).toBeUndefined()
    }
    expect(api).not.toHaveBeenCalled()
  })

""" + line)
    line = "  it('re-arms the scope after a transient failure so the next enumeration retries', async () => {"
    change('lib/legacy-session-owner-backfill.test.ts', line, """  it('does not attempt a server migration in restricted mode', async () => {
    vi.stubGlobal('window', { personalAgentCloud: { restrictedRelay: true } })
    try {
      expect(await enumerateTwice()).toBe(0)
    } finally {
      vi.unstubAllGlobals()
    }
  })

""" + line)

    # This overlay targets the PA-enabled renderer after the work-file hooks
    # above. Never patch the shared Hermes installation or its user profile.
    patch = repo / 'desktop/xiaotuan.patch'
    subprocess.run(['git', 'apply', '-p1', '--whitespace=error', str(patch)],
                   cwd=output, env=isolated_git(output), timeout=30, check=True)
    enable_native_management(change, include)
    enable_queued_questions(change)
    enable_private_board(src,change)
    owner_catalog(src,change)
    # A clean upstream checkout can omit an empty public directory.
    (output / 'public').mkdir(exist_ok=True)
    for asset in ('xiaotuan.png', 'xiaotuan.ico'):
        shutil.copyfile(repo / 'desktop/brand' / asset, output / 'public' / asset)
    (output / 'public/pa-workspace-renderer.json').write_text(
        json.dumps(signature(), sort_keys=True), encoding='utf-8')


def enable_queued_questions(change):
    """Transfer an admitted cloud question from the queue to its own live turn."""
    submit = 'app/session/hooks/use-prompt-actions/submit.ts'
    line = "import { trackPendingSubmission } from '@/store/pending-submissions'"
    change(submit, line, "import { acceptCloudQueue, insertCloudQuestion } from '@/app/cloud-queued-turn'\n" + line)
    line = '              trackPendingSubmission(targetStoredSessionId ?? liveSessionId, {'
    change(submit, line, """              if (queueAdmission && !legacyAccepted && options?.displayKind !== 'hidden') {
                const question = acceptCloudQueue(receiptSessionId, result, buildUserMessage())
                if (question) {
                  // Start won the race against the submit ACK. Keep any deltas already painted.
                  updateSessionState(receiptSessionId, state => state.interrupted || !state.turnLive ? state : ({
                    ...state,
                    messages: insertCloudQuestion(state.messages, question, state.streamId)
                  }), targetStoredSessionId)
                }
              }
""" + line)
    stream = 'app/session/hooks/use-message-stream/gateway-event/message-stream.ts'
    line = "import type { BillingBlock } from '@hermes/shared'"
    change(stream, line, line + "\nimport { finishCloudQueue, insertCloudQuestion, startCloudQueue } from '@/app/cloud-queued-turn'")
    line = '    const seededAt = sessionStateByRuntimeIdRef.current.get(sessionId)?.turnStartedAt'
    change(stream, line, """    const question = event.session_id === sessionId
      ? startCloudQueue(sessionId, event.admission_id, event.profile, occurredAt)
      : undefined
""" + line)
    line = '        // Backend accepted the turn — the no-payload settle gate below may'
    change(stream, line, '        messages: insertCloudQuestion(state.messages, question),\n' + line)
    line = '    lightOwnMessagingTurn(sessionId, event.admission_id, event.profile)'
    change(stream, line, '    if (event.session_id === sessionId) finishCloudQueue(sessionId, event.admission_id, event.profile)\n' + line)


def owner_catalog(src, change):
    """Don't offer writes the active placement cannot service."""
    def imports(file, model=False, tools=False):
        prefix = "import { nativeManagement } from '@/app/cloud-relay'\n"
        if model or tools:
            name = 'SavedProvider' if model else 'cloudToolState'
            prefix += "import { "+name+" } from '@/app/cloud-native-catalog'\n"
        path = src/file
        code = path.read_text(encoding='utf8')
        if 'import { nativeManagement }' in code:
            raise ValueError(file)
        path.write_text(prefix+code, encoding='utf8', newline='\n')

    provider='app/settings/providers-settings.tsx'
    imports(provider,model=True)
    line = "import { SavedProvider } from '@/app/cloud-native-catalog'"
    change(provider, line, line + "\nimport { useCloudModelOptions } from '@/app/cloud-model-options'")
    line = '  const scopeProfile = useStore($settingsRequestProfile)'
    change(provider, line, line + """
  const { catalog } = useCloudModelOptions(nativeManagement() && view === 'keys', undefined, scopeProfile)""")
    change(provider, "    if (info.category !== 'provider') {",
           "    if (info.category !== 'provider' || (nativeManagement() && !('managed' in info && info.managed === true))) {")
    change(provider, '  const hasOauth = oauthProviders.length > 0', """
  if (nativeManagement() && view === 'accounts') return (
    <SettingsContent>
      <SettingsProfileScope className="mb-5" />
      <p className="mb-3 text-sm">这台云电脑通过 API 密钥连接模型服务商。已保存的密钥仅能替换或移除。</p>
      <div className="flex gap-2">
        <Button size="sm" onClick={()=>onViewChange('keys')}>管理 API 密钥</Button>
        <Button size="sm" variant="ghost" onClick={()=>onViewChange('local')}>本机模型</Button>
      </div>
    </SettingsContent>
  )
  const hasOauth = oauthProviders.length > 0""")
    line = '        <LocalEndpointRow onOpen={reason => startManualLocalEndpoint(reason, scopeProfile)} />'
    change(provider, line, """        {nativeManagement()
          ? <p className="mb-3 text-xs leading-5 text-(--ui-text-tertiary)">
              保存后可测试连接或指定模型。密钥由云端凭据服务保管，切换默认模型需单独确认。
            </p>
          : <LocalEndpointRow onOpen={reason => startManualLocalEndpoint(reason, scopeProfile)} />}""")
    line='                      rowProps={rowProps}\n                    />'
    change(provider,line,line+"""
                    {nativeManagement() && group.primary[1].is_set && group.primary[1].provider &&
                      <SavedProvider envName={group.primary[0]} provider={group.primary[1].provider}
                        key={group.primary[0]} catalog={catalog.isError ? undefined : catalog.data}
                        onSelected={onMainModelChanged} />}""")

    tools='app/capabilities/toolsets/toolsets-tab.tsx'
    imports(tools,tools=True)
    change(tools, 'toolsets.filter(ts => isDesktopToolsetVisible(ts.name))',
           'toolsets.filter(ts => isDesktopToolsetVisible(ts.name) && (!nativeManagement() || !cloudToolState(ts)))')
    change(tools, '    const label = toolsetDisplayLabel(toolset)',
           '    const label = toolsetDisplayLabel(toolset)\n    const placement = nativeManagement() && cloudToolState(toolset)')
    change(tools, '      action: (\n        <CatalogSwitch',
           '      action: placement ? <span className="text-xs text-(--ui-text-tertiary)">{placement}</span> : (\n        <CatalogSwitch')
    change(tools,'      await setToolsetEnabled(toolset.name, enabled, profile)',
           '      await setToolsetEnabled(toolset.name, enabled, profile)\n      if (nativeManagement()) refreshToolsets()')
    change(tools, '        actions={\n          <CatalogSwitch',
           '        actions={nativeManagement() ? <span className="text-xs text-(--ui-text-tertiary)">敏感操作需逐次确认</span> :\n          <CatalogSwitch')
    detail='app/capabilities/toolsets/toolset-detail.tsx'
    imports(detail, tools=True)
    line = '  const label = toolsetDisplayLabel(toolset)'
    change(detail,line,line+"""
  if (nativeManagement()) {
    const placement = cloudToolState(toolset)
    return <>
      <DetailHeader description={asText(toolset.description) || t.skills.noDescription} title={label} />
      <div className="text-sm leading-6 text-(--ui-text-secondary)">
        {placement || '已接入云端工作区。开关控制小团能否请求这项能力，敏感操作仍需逐次确认。'}
      </div>
      {tools.length>0 && <div className="flex flex-wrap gap-1">
        {tools.map(name => <ToolChip key={name}>{name}</ToolChip>)}
      </div>}
    </>
  }""")
    messaging='app/messaging/index.tsx'
    imports(messaging)
    line='                  selected && (\n                    <PlatformActionBar'
    change(messaging, line, line.replace('selected &&','selected && !nativeManagement() &&'))
    line='      {/* Pending pairing requests.'
    change(messaging,line,"""      {nativeManagement() ?
        <section className="rounded-xl border border-(--ui-border-subtle) p-4 text-sm leading-6">
          <h4 className="font-medium">{platform.configured ? '由云端管理' : '尚未接入此平台'}</h4>
          <p className="mt-1 text-(--ui-text-tertiary)">这里显示云端连接状态。外部账号需要单独授权，当前提醒和审批可在「站内通知」中查看。</p>
        </section> : <>
""" + line)
    line='      )}\n    </>\n  )\n}\n\nfunction PlatformActionBar('
    change(messaging,line,line.replace('    </>', '      </>}\n    </>'))

    plugins='app/capabilities/plugins/plugins-tab.tsx'
    imports(plugins)
    line='    const setEnabled = (enable: boolean) => {'
    change(plugins,line,"""    if (nativeManagement()) {
      return desktop?.kind==='bundled'
        ? <CatalogSwitch aria-label={pkg.name} size="xs" checked={desktop.status==='loaded'}
            onCheckedChange={enable=>void setPluginEnabled(desktop.id, enable)}/>
        : <span className="text-xs text-(--ui-text-tertiary)">{agent?'云端管理':'需单独授权'}</span>
    }
""" + line)
    line='  const notice =\n    status ==='
    change(plugins,line,"""  const [explore,setExplore]=useState(false)
  const notice =
    status ===""")
    change(plugins,'      headerActions={<PluginActions profile={profile} />}',
           """      headerActions={nativeManagement()
        ? <Button size="xs" variant="ghost" onClick={()=>setExplore(old=>!old)}>
            {explore?'已安装':'浏览目录'}
          </Button> : <PluginActions profile={profile} />}
      managedInstalledOnly={nativeManagement() && !explore}""")
    change(plugins,'      notice={notice}',
           """      notice={notice ?? (nativeManagement() ?
        <div className="my-2 text-xs leading-5 text-(--ui-text-tertiary)">
          {explore?'外部插件可浏览。下载安装需要单独的云端授权。':'内置桌面插件可直接启用。开启 Kanban 后，可从侧栏打开个人看板。'}
        </div> : null)}""")
    change(plugins,'        return pkg ? packageSwitch(pkg) : null',
           """        return pkg ? packageSwitch(pkg) : nativeManagement() ?
          <span className="text-xs text-(--ui-text-tertiary)">仅供浏览</span> : null""")
    line='        return (\n          <PackageRow'
    change(plugins,line,"""        if (nativeManagement()) return <div className="flex items-center justify-between gap-3 p-3">
          <span className="text-sm">{pkg.name}</span>{packageSwitch(pkg)}
        </div>
""" + line)
    browser='app/capabilities/catalog/catalog-browser.tsx'
    change(browser,'  installedEntries?: CatalogEntry[]','  managedInstalledOnly?: boolean\n  installedEntries?: CatalogEntry[]')
    change(browser,'  installedEntries,\n','  installedEntries,\n  managedInstalledOnly,\n')
    change(browser,'  const entries = mergeInstalled(data ?? [], installedEntries ?? [], matchInstalled)',
           '  const entries = managedInstalledOnly ? (installedEntries ?? []) : mergeInstalled(data ?? [], installedEntries ?? [], matchInstalled)')
    change(browser,'  const discover = isDiscoverView(facets, deferredQuery, kind)',
           '  const discover = !managedInstalledOnly && isDiscoverView(facets, deferredQuery, kind)')
    change(browser,'          {error && entries.length > 0 && (','          {!managedInstalledOnly && error && entries.length > 0 && (')


def enable_private_board(src, change):
    """Keep upstream cards, columns and settings. A personal board has no dispatcher."""
    sdk = 'sdk/index.ts'
    line = "import { capabilityScoped, getApiRequestConnection } from '@/api/client'"
    change(sdk, line, "import { nativeManagement } from '@/app/cloud-relay'\n"+line)
    change(sdk, 'export const host = {', 'export const host = {\n  get manualKanban() { return nativeManagement() },')

    base = 'plugins/kanban/'
    api, board, switcher, drawer, plugin = [base + f for f in (
        'api.ts', 'board.tsx', 'board-switcher.tsx', 'drawer.tsx', 'plugin.tsx')]
    # No plugin socket to the internal gateway. The page invalidates on its
    # own confirmed mutations. Do not keep the worker alive from the status bar.
    line = '  const open = (selectedSlug: string) => {'
    change(api, line, line+'\n    if (host.manualKanban) return')
    line = 'function autoNudge(): void {'
    change(api, line, line+'\n  if (host.manualKanban) return')
    line = 'function call<T>(path: string, opts?: PluginRestOptions): Promise<T> {'
    change(api, line, line+"""
  if (host.manualKanban && opts?.body && typeof opts.body==='object' &&
      'status' in opts.body && opts.body.status==='done') {
    opts={...opts,body:{result:'用户在个人看板手动标记完成',...opts.body}}
  }""")
    change(plugin, '    refetchInterval: 60_000', '    enabled: !host.manualKanban,\n    refetchInterval: host.manualKanban ? false : 60_000')
    change(board, '    refetchInterval: 60_000', '    refetchInterval: host.manualKanban ? false : 60_000')
    change(drawer, '    refetchInterval: 30_000', '    refetchInterval: host.manualKanban ? false : 30_000')
    change(drawer, '    refetchInterval: running ? 3_000 : 15_000', '    refetchInterval: host.manualKanban ? false : running ? 3_000 : 15_000')
    change(board, '        assignee: assignee === PARKED ?', '        assignee: host.manualKanban || assignee === PARKED ?')
    change(board, '        workspace_kind: workspaceKind,', "        workspace_kind: host.manualKanban ? 'scratch' : workspaceKind,")
    change(board, '      {board && <Intro />}',
           """      {host.manualKanban
        ? <div className="px-4 pb-2 text-xs text-(--ui-text-tertiary)">个人看板只记录进度。需要小团执行时，请在会话中交代任务。</div>
        : board && <Intro />}""")
    change(board, '      {settingsOpen && <OrchestrationPanel />}',
           '      {!host.manualKanban && settingsOpen && <OrchestrationPanel />}')
    # Preserve the stock layout for other local/remote Hermes connections.
    def stock_only(file, first, after):
        raw = (src/file).read_text(encoding='utf-8')
        if raw.count(first) != 1:
            raise ValueError(f'unexpected section {file} {first}')
        i = raw.index(first)
        j = raw.index(after, i+len(first))
        region = raw[i:j].rstrip()
        change(file, region, '{!host.manualKanban && <>'+region+'</>}')
    stock_only(board,'<Field label={k.workspace}>','\n          </div>')
    stock_only(board,"{workspaceKind !== 'scratch' && (",'{parents.length > 0 && (')
    stock_only(board,'<label className="flex cursor-pointer items-center gap-2 text-[0.75rem] text-(--ui-text-secondary)">',
               '{error && <span')
    stock_only(board,'<div className="mr-auto flex items-center gap-1 text-[0.75rem] text-(--ui-text-tertiary)">',
               '<Button onClick={onClose} variant="text">')
    stock_only(board,'<Tip label={k.orchestrationSettings}>',"<Button onClick={() => setAddStatus('triage')}")
    stock_only(board,"<DropdownMenu onOpenChange={open => setMenu(open ? 'assign' : null)}",
               '<Button disabled={busy} onClick={() => bulk.mutate({ archive: true })}')
    stock_only(drawer,'<MetaRow label={k.assignee}>',"{typeof task.priority === 'number'")
    stock_only(drawer,'<MetaRow label={k.model}>','{(detail.links.parents')
    stock_only(drawer,'<EstimateSection id={task.id} />','</aside>')
    stock_only(switcher,'<DropdownMenuItem onSelect={() => setSettingsFor(current)}>','\n            </>')
    stock_only(switcher,'<DropdownMenuSeparator />\n          {current && (\n            <DropdownMenuItem onSelect={() => void runExport', '{/* ' + chr(96) + 'default')
    line='      <ProjectPicker onChange={setProject} value={project} />\n    </BoardDialog>\n  )\n}\n\n/** Name-only edit'
    change(switcher,line,line.replace('<ProjectPicker onChange={setProject} value={project} />',
                                      '{!host.manualKanban && <ProjectPicker onChange={setProject} value={project} />}'))
    # Preserve titles in all languages. Slugs are ASCII in the upstream database.
    line='  const slug = name\n    .trim()'
    change(switcher,line,'  const normalized = name\n    .trim()')
    line="    .replace(/^-+|-+$/g, '')"
    change(switcher,line,line+"""
  const slug = host.manualKanban && name.trim()
    ? (normalized || 'board-' + Array.from(name.trim(), c => c.codePointAt(0)?.toString(36)).join('-')).slice(0, 48).replace(/-+$/,'')
    : normalized""")


def enable_native_management(change, include):
    # Cron is normally a modal. Host the same component inside its page or
    # split pane so that changing tabs never stacks two navigation layers.
    cron = 'app/cron/index.tsx'
    change(cron, 'interface CronViewProps extends React.ComponentProps<\'section\'> {',
           "interface CronViewProps extends React.ComponentProps<'section'> {\n  embedded?: boolean")
    change(cron, 'export function CronView({ onClose,', 'export function CronView({ embedded, onClose,')
    change(cron, '<Panel closeLabel={c.close}', '<Panel embedded={embedded} closeLabel={c.close}')
    panels = 'app/overlays/panel.tsx'
    change(panels, 'interface PanelProps {', 'interface PanelProps {\n  embedded?: boolean')
    change(panels, 'export function Panel({', 'export function Panel({\n  embedded,')
    anchor = '}: PanelProps) {'
    change(panels, anchor, anchor + """
  if (embedded) return (
    <section className={cn('flex h-full min-h-0 w-full flex-col px-5 pb-4 pt-3', className, contentClassName)}>
      {children}
    </section>
  )""")
    for file in ('lib/desktop-git.ts', 'app/session/hooks/use-session-list-actions.ts', 'app/settings/index.tsx'):
        change(file, 'import { restrictedCloudRelay }', 'import { nativeManagement, restrictedCloudRelay }')
        change(file, 'restrictedCloudRelay()', '(restrictedCloudRelay() && !nativeManagement())')
    change('lib/desktop-git.ts', 'return isDesktopFsRemoteMode() ? remoteGit',
           'return nativeManagement() || isDesktopFsRemoteMode() ? remoteGit')
    def owner(file, anchor):
        change(file, anchor, "import { nativeManagement } from '@/app/cloud-relay'\n" + anchor)

    # A typed follow-up belongs in the server FIFO. The local Hermes default
    # would first try session.redirect, which cancels a live generation.
    mode = 'app/session/hooks/use-busy-input-mode.ts'
    include(mode, "import { useStore } from '@nanostores/react'", 'restrictedCloudRelay')
    change(mode, '  const configured = !canonical &&',
           "  const configured: BusyInputMode | null = restrictedCloudRelay() ? 'queue' : !canonical &&")
    composer = 'app/chat/composer/hooks/use-composer-submit.ts'
    include(composer, "import { SLASH_COMMAND_RE } from '@hermes/shared'",
            'cloudAttachmentWarning, restrictedCloudRelay')
    change(composer, '            current.onSteer &&', '            !restrictedCloudRelay() && current.onSteer &&')
    change(composer, "  const steerDraft = (mode: 'interrupt' | 'steer' = 'interrupt') => {",
           """  const steerDraft = (mode: 'interrupt' | 'steer' = 'interrupt') => {
    if (restrictedCloudRelay()) {
      if (draftRef.current.trim() && !attachments.length) queueCurrentDraft()
      return
    }""")
    line = '    const parked = answerParkedCardWithDraft(text, payloadPresent)'
    change(composer, line, """    const warning = cloudAttachmentWarning(attachments)
    if (warning && !queueEdit) {
      notify({ kind: 'warning', title: '消息未发送', message: warning })
      return
    }

""" + line)
    upload = 'app/session/hooks/use-prompt-actions/index.ts'
    include(upload, "import { uploadServerOwnedImage } from './upload-server-image'",
            'cloudAttachmentWarning, restrictedCloudRelay')
    line = '  const path = attachment.path ?? \'\''
    change(upload, line, """  const warning = cloudAttachmentWarning([attachment])
  if (warning) throw new Error(warning)
""" + line)
    change(upload, "      const needsUpload =\n        attachment.kind === 'file' &&",
           "      const needsUpload =\n        !restrictedCloudRelay() && attachment.kind === 'file' &&")
    tests = 'app/chat/composer/hooks/use-composer-submit.test.tsx'
    line = "  it('routes a refused native steer through canonical queue admission', async () => {"
    change(tests, line, """  it.each([false, true])('preserves a cloud image draft before admission (busy %s)', busy => {
    vi.stubGlobal('personalAgentCloud', { restrictedRelay: true, nativeManagement: true })
    try {
      const view = renderSubmitHook({ busy, text: 'keep this draft',
        attachments: [{ id: 'sample', label: 'sample.png', kind: 'image', path: 'sample.png' }] })
      act(() => view.hook.result.current.submitDraft())
      expect(view.clearDraft).not.toHaveBeenCalled()
      expect(view.onSubmit).not.toHaveBeenCalled()
      expect(view.onSteer).not.toHaveBeenCalled()
      expect(view.queueCurrentDraft).not.toHaveBeenCalled()
    } finally { vi.unstubAllGlobals() }
  })

""" + line)

    # Stashed fresh-draft keys have no owner or server row. A probe of such
    # a key could falsely mark an unsent composition as gone.
    prune = 'store/dead-session-prune.ts'
    change(prune, 'import { clearSessionDraft, stashedDraftScopes }',
           'import { clearSessionDraft, isFreshDraftScope, stashedDraftScopes }')
    change(prune, '  return [...candidates].filter(id => {',
           '  return [...candidates].filter(id => {\n    if (isFreshDraftScope(id)) return false')
    prune_test = 'store/dead-session-prune.test.ts'
    line = "      $sessions.set([row('a'), row('b')])\n      expect(vi.getTimerCount()).toBe(1)"
    change(prune_test, line, """      $sessions.set([row('a'), row('b')])
      // Flush the zero-delay persistence write, without advancing the sweep.
      vi.advanceTimersByTime(0)
      expect(getSessionMock).not.toHaveBeenCalled()
      expect(vi.getTimerCount()).toBe(1)""")
    line = "    stashSessionDraft('__new__', 'brand new', [])"
    change(prune_test, line, line + "\n    stashSessionDraft('__new__:instance', 'unsent', [])")
    line = "    expect(takeSessionDraft('__new__').text).toBe('brand new')"
    change(prune_test, line, line + """
    expect(takeSessionDraft('__new__:instance').text).toBe('unsent')
    expect(getSessionMock.mock.calls.some(([id]) => id.startsWith('__new__'))).toBe(false)""")
    probe = 'app/session/hooks/use-session-actions/utils.ts'
    line = "import { getSession } from '@/hermes'"
    change(probe, line, line + "\nimport { isFreshDraftScope } from '@/store/composer'")
    line = '): Promise<StoredSessionProbe> {'
    change(probe, line, line + "\n  if (isFreshDraftScope(storedSessionId)) return { status: 'inconclusive' }")
    git = 'lib/desktop-git.ts'
    change(git, 'import { nativeManagement, restrictedCloudRelay }',
           'import { nativeManagement, outsideCloudWorkspace, restrictedCloudRelay }')
    change(git, "repoStatus: repoPath => gitGet<HermesRepoStatus | null>",
           "repoStatus: repoPath => outsideCloudWorkspace(repoPath) ? Promise.resolve(null) : gitGet<HermesRepoStatus | null>")
    change(git, "      gitGet<HermesReviewList>('review/list',",
           "      outsideCloudWorkspace(repoPath) ? Promise.resolve({ base: null, files: [] }) : gitGet<HermesReviewList>('review/list',")
    change(git, "    revParse: async (repoPath, ref) =>",
           "    revParse: async (repoPath, ref) => outsideCloudWorkspace(repoPath) ? null :")
    # Preserve the contributed board when enabled. A disabled plugin's deep
    # link belongs to its settings, never the chat session lookup ladder.
    routes = 'app/routes.ts'
    change(routes, 'RESERVED_PATHS.has(path) || isContributedPath(path)',
           "RESERVED_PATHS.has(path) || (restrictedCloudRelay() && path === '/kanban') || isContributedPath(path)")
    surfaces = 'app/contrib/surfaces.tsx'
    include(surfaces, "import { Navigate, Route, Routes, useParams } from 'react-router'", 'restrictedCloudRelay')
    line = '      <Route element={chatView} path=":sessionId" />'
    change(surfaces, line, """      {restrictedCloudRelay() && !routeContributions.some(route => route.path === '/kanban') &&
        <Route path="kanban" element={<Navigate replace to="/capabilities?tab=plugins&plugin=kanban" />} />}
""" + line)

    voice = 'api/system.ts'
    line = 'export const AUDIO_SPEAK_MIN_REQUEST_TIMEOUT_MS = 180_000'
    owner(voice, line)
    change(voice, line, "import { speechPayload } from '@/app/cloud-speech'\n" + line)
    change(voice, 'export function transcribeAudio(', 'export async function transcribeAudio(')
    change(voice, '    body: {\n      data_url: dataUrl,',
           '    body: nativeManagement() ? await speechPayload(dataUrl) : {\n      data_url: dataUrl,')
    out = 'lib/voice-playback.ts'
    owner(out, "import { resolveGatewayWsUrl } from '@hermes/shared'")
    line = 'export async function resolveSpeakStreamUrl(owner?: OwnerScope): Promise<null | string> {'
    change(out, line, line + '\n  if (nativeManagement()) return null')
    mic = 'lib/voice-stream.ts'
    owner(mic, "import type { ResolvedOwner } from '@/hermes'")
    line = '): Promise<DictationStreamSession | null> {'
    change(mic, line, line + '\n  if (nativeManagement()) return null')
    panel = 'app/settings/config-settings.tsx'
    line = "import { useStore } from '@nanostores/react'"
    owner(panel, line)
    change(panel, line, "import { SpeechSettings } from '@/app/cloud-speech'\n" + line)
    line = '  const visibleFields = ('
    change(panel, line, """  if (nativeManagement() && activeSectionId === 'voice') return renderPage(<>
    <SpeechSettings />
    <ListRow description={c.voiceShortcutHintDesc} title={c.voiceShortcutHintTitle} />
  </>)

""" + line)

    local = 'app/settings/local-models-settings.tsx'
    owner(local, "import { useNavigate } from 'react-router'")
    line = "import { NEW_CHAT_ROUTE } from '@/app/routes'"
    change(local, line, "import { LocalTest } from '@/app/cloud-local'\n" + line)
    change(local, "        navigate(NEW_CHAT_ROUTE)", "        if (!nativeManagement()) navigate(NEW_CHAT_ROUTE)")
    change(local, 'const { data: status } = useLocalModelsStatus',
           'const { data: status, isError: statusError, refetch: retryStatus } = useLocalModelsStatus')
    change(local, 'const { data: catalog } = useQuery',
           'const { data: catalog, isError: catalogError, refetch: retryCatalog } = useQuery')
    line = '  if (!status || !catalog) {'
    change(local, line, line + """
    if (nativeManagement() && (statusError || catalogError)) {
      return <SettingsContent>
        <p role="alert" className="text-sm">暂时无法读取本机模型。请检查本机 Hermes 运行环境，云端会话可继续使用。</p>
        <button className="mt-3 rounded-lg border px-3 py-1.5 text-sm" onClick={()=>{
          void retryStatus(); void retryCatalog()
        }}>重试</button>
      </SettingsContent>
    }""")
    change(local, '<ActiveProfileNote className="mb-5" />', """{nativeManagement()
        ? <LocalTest key={status.active_model_id ?? ''} model={status.server_running ? status.active_model_id ?? null : null} />
        : <ActiveProfileNote className="mb-5" />}""")
    quick = 'app/settings/local-models-quickstart.tsx'
    owner(quick, "import { SettingsContent } from './primitives'")
    change(quick, '{heroModel.downloaded', """{nativeManagement()
                  ? '仅安装到这台电脑，可在此页试用。下载量约 ' + heroModel.size_label + '，不影响云端模型。'
                  : heroModel.downloaded""")
    jobs = 'store/local-runtime-jobs.ts'
    line = "      message:\n        job.kind === 'model-download'"
    owner(jobs, "import type { LocalModelsScope } from '@/api/local-models'")
    change(jobs, line, """      message:
        nativeManagement() && (job.kind==='quickstart' || job.kind==='model-activate')
          ? '本机模型已就绪，可在本机模型页试用。'
          : job.kind === 'model-download'""")
    browse = 'app/settings/local-models-browse.tsx'
    owner(browse, "import { type QueryClient, useQueryClient } from '@tanstack/react-query'")
    line = "  const [query, setQuery] = useState<string>('')"
    change(browse, line, line + "\n  const [draft, setDraft] = useState('')\n  const [attempt, setAttempt] = useState(0)")
    change(browse, "  }, [query, owner])", "  }, [query, owner, attempt])")
    line = '        <SearchField'
    change(browse, line, """        {nativeManagement() ? <form className="flex items-center gap-2" onSubmit={e=>{
          e.preventDefault();setQuery(draft.trim());setAttempt(x=>x+1)
        }}>
          <SearchField containerClassName="flex-1" inputClassName="flex-1" onChange={text=>{
            setDraft(text)
            if (text.trim()!==query) {searchSeq.current++;setQuery('');setError(null)}
          }} placeholder={copy.browsePlaceholder} value={draft}/>
          <Button type="submit" size="sm" disabled={searching || draft.trim().length<2}>搜索</Button>
        </form> : <SearchField""")
    change(browse, "          value={query}\n        />", "          value={query}\n        />}")

    fs = 'lib/desktop-fs.ts'
    owner(fs, "import { hermesApi } from '@/api/client'")
    change(fs, "return $connection.get()?.mode === 'remote'",
           "return nativeManagement() || $connection.get()?.mode === 'remote'")
    change(fs, 'export async function writeDesktopFileText(path: string, content: string)',
           'export async function writeDesktopFileText(path: string, content: string, stamp?: string)')
    change(fs, "('/api/fs/write-text', { content, path })",
           "('/api/fs/write-text', { content, path, ...(nativeManagement() ? stamp ? {stamp} : {create:true} : {}) })")
    editor = 'app/chat/right-rail/preview-file.tsx'
    owner(editor, "import { useStore } from '@nanostores/react'")
    change(editor, "      if (!force) {\n        try {\n          const current = await readTextPreview(filePath)",
           """      let revision: string | undefined
      if (nativeManagement()) {
        const check = await readTextPreview(filePath)
        revision = (check as {stamp?: string}).stamp
        if (!revision || check.binary || check.truncated || (!force && (check.text ?? '') !== baselineRef.current)) {
          setConflict(true)
          return
        }
      } else if (!force) {
        try {
          const current = await readTextPreview(filePath)""")
    change(editor, "      await writeDesktopFileText(filePath, draftRef.current)", """      if (nativeManagement()) await writeDesktopFileText(filePath, draftRef.current, revision)
      else await writeDesktopFileText(filePath, draftRef.current)""")
    line = 'export async function renameDesktopPath(path: string, newName: string): Promise<string> {'
    change(fs, line, line + """
  if (nativeManagement()) {
    return (await remoteFsApi<{path: string}>('/api/fs/rename', {path, name: newName})).path
  }""")
    line = 'export async function trashDesktopPath(path: string): Promise<void> {'
    change(fs, line, line + """
  if (nativeManagement()) {
    await remoteFsApi('/api/fs/trash', {path})
    return
  }""")
    line = 'export async function revealDesktopPath(path: string): Promise<void> {'
    change(fs, line, line + """
  if (nativeManagement() && /^\\/workspace(?:\\/|$)/.test(path)) {
    throw new Error('这是云端文件，请在「技能与工具 → 云端工作区」打开。')
  }""")

    models = 'lib/model-options.ts'
    # The private Hermes gateway reports its internal transport model in every
    # session snapshot. Only the vault's model/options knows the user selection.
    controls = 'app/chat/composer/controls.tsx'
    line = "import { ModelPill } from './model-pill'"
    change(controls, line, line + "\nimport { nativeManagement, restrictedCloudRelay } from '@/app/cloud-relay'")
    line = '          {hideModelPill ? null : ('
    change(controls, line, """          {hideModelPill || nativeManagement() ? null : restrictedCloudRelay() ? (
            <span className="text-xs text-muted-foreground">云端默认模型</span>
          ) : (""")
    owner(models, "import { getGlobalModelOptions, type HermesGateway } from '@/hermes'")
    line = '  const dispatch = request ?? (gateway ? gateway.request.bind(gateway) : null)'
    change(models, line, '  if (nativeManagement()) return restModelOptions(explicitOnly, refresh, profile)\n' + line)
    main = 'app/settings/model-settings.tsx'
    owner(main, "import { useStore } from '@nanostores/react'")
    # Hermes initializes the settings fields once on mount. On a cloud computer
    # the persisted selection can change while the page stays open. Keep the
    # upstream controls but display the same directory as both composers.
    line = "import { setMainModelAssignment } from '@/store/model-assignment'"
    change(main, line, line + "\nimport { reconcileCloudModel, useCloudModelDraft } from '@/app/cloud-model-options'")
    line = "  const showMain = subpage === undefined || subpage === 'main'"
    change(main, line, line + """
  const managedMain = nativeManagement() && showMain
  const cloud = useCloudModelDraft(managedMain, scopeProfile)""")
    change(main, 'const [mainModel, setMainModel]', 'const [localMainModel, setMainModel]')
    change(main, 'const [selectedProvider, setSelectedProvider]', 'const [localProvider, setSelectedProvider]')
    line = "  const [selectedModel, setSelectedModel] = useState('')"
    change(main, line, """  const [localModel, setSelectedModel] = useState('')
  const mainModel = managedMain ? cloud.current ?? null : localMainModel
  const selectedProvider = managedMain ? cloud.value?.provider ?? '' : localProvider
  const selectedModel = managedMain ? cloud.value?.model ?? '' : localModel""")
    change(main, 'useMemo(() => withCustomModels(catalogProviders, customModels), [catalogProviders, customModels])',
           """useMemo(() => managedMain
    ? cloud.current?.providers ?? []
    : withCustomModels(catalogProviders, customModels), [managedMain, cloud.current, catalogProviders, customModels])""")
    change(main, """          getGlobalModelInfo(scopeProfile),
          getGlobalModelOptions(undefined, scopeProfile),""", """          managedMain ? null : getGlobalModelInfo(scopeProfile),
          managedMain ? null : getGlobalModelOptions(undefined, scopeProfile),""")
    change(main, """    [m.loadFailed, scopeProfile, setCaughtError]
  )

  useEffect(() => {
    void refresh()""", """    [managedMain, m.loadFailed, scopeProfile, setCaughtError]
  )

  useEffect(() => {
    void refresh()""")
    change(main, """      setApplying(false)
    }
  }, [
    m,
    onMainModelChanged,""", """      if (managedMain) await reconcileCloudModel()
      setApplying(false)
    }
  }, [
    m,
    managedMain,
    onMainModelChanged,""")
    change(main, """      {showMain && (
        <section>""", """      {managedMain && !cloud.current ? (
        <div role="status" className="flex items-center gap-3 text-sm text-muted-foreground">
          {cloud.reading ? '正在读取云端模型…' : '模型未同步'}
          <Button size="sm" disabled={cloud.reading} onClick={() => void cloud.refresh()}>重新读取</Button>
        </div>
      ) : showMain && (
        <section>""")
    change(main, '{m.appliesDesc}',
           """{managedMain ? '切换后，所有设备的后续请求都会使用新模型，包括还在排队的消息。' : m.appliesDesc}
            {managedMain && cloud.dirty && cloud.current && <span className="mt-1 block" role="status">
              云端当前使用 {cloud.current.provider} / {cloud.current.model}，以下选择尚未应用。
            </span>}""")
    change(main, 'onValueChange={switchProvider} value={selectedProviderRow?.slug',
           'onValueChange={managedMain ? cloud.chooseProvider : switchProvider} value={selectedProviderRow?.slug')
    change(main, 'onValueChange={setSelectedModel}', 'onValueChange={managedMain ? cloud.chooseModel : setSelectedModel}')
    change(main, 'disabled={!selectedProvider || !selectedModel || applying}',
           'disabled={!selectedProvider || !selectedModel || applying || (managedMain && (!cloud.dirty || cloud.reading))}')
    picker = 'app/session/hooks/use-model-controls.ts'
    line = "import { getGlobalModelInfo } from '@/hermes'"
    owner(picker, line)
    change(picker, line, line + "\nimport { setMainModelAssignment } from '@/store/model-assignment'")
    line = '      paintSelection()\n      cacheSelection(selection.provider, selection.model)'
    change(picker, line, """      if (nativeManagement()) {
        try {
          await setMainModelAssignment({provider: selection.provider, model: selection.model})
          paintSelection()
          cacheSelection(selection.provider, selection.model)
          notify({kind: 'success', title: '已切换云端默认模型', message: selection.model})
          return true
        } catch (error) {
          notifyError(error, '未更改云端模型')
          return false
        }
      }

""" + line)
    reload = 'lib/mcp-reload.ts'
    probes = 'app/capabilities/mcp/use-mcp-probes.ts'
    owner(probes, "import { type RefObject, useEffect, useMemo, useRef, useState } from 'react'")
    change(probes, "      } else {\n        void runProbe(serverName)",
           "      } else if (!nativeManagement()) {\n        void runProbe(serverName)")
    queries = 'app/capabilities/connectors/data/queries.ts'
    owner(queries, "import { GATEWAY_NOT_CONNECTED_MESSAGE } from '@/api/client'")
    line = '      const [list, runtime] = await Promise.all([listMcpServers(scope), mcpServerStatus(scope)])'
    # The plugin-only RPC returns servers contributed by plugins running inside
    # the gateway. Standalone servers are already joined from config.mcp_servers.
    change(queries, line, "      if (nativeManagement()) return NO_PLUGIN_SERVERS\n" + line)
    owner(reload, "import { translateNow } from '@/i18n'")
    line = '): Promise<McpReloadOutcome> {'
    change(reload, line, line + """
  if (nativeManagement()) {
    // Managed stdio servers start on demand, not in the Hermes host process.
    await window.hermesDesktop.api({path: '/api/mcp/servers'})
    notify({kind: 'info', message: '云端配置已更新。可在「云端工作区 → MCP」中测试和调用工具。'})
    return {deferred: false, unavailable: [], sessionServers: null}
  }""")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare(args.source, args.output)
