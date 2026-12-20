import { api } from './cloud-api'
import type { LibraryFile } from './cloud-search-model'

type LibraryPage = { files: LibraryFile[]; next?: number | null }

// The server mixes pinned inputs and immutable reports on one offset cursor.
// Read metadata only. A run of input-only pages does not prove there are no reports.
export async function libraryBatch(offset: number, signal: AbortSignal, reportsOnly = false) {
  let next: number | undefined = offset
  const files: LibraryFile[] = []
  for (let i = 0; i < 4 && next !== undefined; i++) {
    const page: LibraryPage = await api('tools/library?offset=' + next, undefined, signal)
    signal.throwIfAborted()
    if (!Array.isArray(page?.files) || page.files.length > 20 ||
        page.files.some(f => !f || !['input', 'report'].includes(f.kind) ||
          !/^[0-9a-f]{32}$/.test(f.id) || !/^[0-9a-f]{64}$/.test(f.sha256) ||
          typeof f.name !== 'string' || !f.name || !Number.isFinite(f.created) || !Number.isFinite(new Date(f.created * 1000).getTime()) ||
          !Number.isSafeInteger(f.size) || f.size <= 0 || f.size > 1048576)) {
      throw new Error('文件目录格式有误')
    }
    if (page.next != null && (!Number.isSafeInteger(page.next) || page.next <= next || page.next > 2048)) {
      throw new Error('文件目录分页有误')
    }
    files.push(...page.files.filter(f => !reportsOnly || f.kind === 'report'))
    next = page.next ?? undefined
    if (reportsOnly && files.length) break
  }
  return { files, next }
}

export function mergeFiles(previous: LibraryFile[], batch: LibraryFile[]) {
  const byId = new Map(previous.map(file => [file.id, file]))
  for (const file of batch) byId.set(file.id, file)
  return [...byId.values()]
}
