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

    # Restricted Connector sessions do not expose repository or migration APIs.
    view = "app/chat/index.tsx"
    anchor = "import { useSessionView } from './session-view'"
    change(view, anchor, anchor + "\nimport { useNativeWorkFile } from '../cloud-files'")
    anchor = '  const setupChat = useSetupChatView()'
    change(view, anchor, '  const workFile = useNativeWorkFile(storedId, activeSessionId)\n' + anchor)
    # Keep the file controls inside the measured native composer, including
    # when the composer is detached from its pane or wraps on a narrow display.
    anchor = '              <ChatBar\n'
    change(view, anchor, anchor + '                workControls={workFile.controls}\n')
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
    # A clean upstream checkout can omit an empty public directory.
    (output / 'public').mkdir(exist_ok=True)
    for asset in ('xiaotuan.png', 'xiaotuan.ico'):
        shutil.copyfile(repo / 'desktop/brand' / asset, output / 'public' / asset)
    (output / 'public/pa-workspace-renderer.json').write_text(
        json.dumps(signature(), sort_keys=True), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare(args.source, args.output)
