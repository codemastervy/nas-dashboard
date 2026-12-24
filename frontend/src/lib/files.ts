/** File-list logic with no React in it, so it can be tested on its own. */

export interface Item { path: string }

/**
 * What a click does to the selection.
 *
 * Plain click: just this one. Ctrl/Cmd: add or remove it. Shift: everything
 * between the last clicked item and this one, in the order on screen.
 */
export function nextSelection(
  items: Item[], current: Set<string>, anchor: string | null, clicked: string,
  keys: { toggle: boolean; range: boolean },
): Set<string> {
  if (keys.range && anchor) {
    const from = items.findIndex((i) => i.path === anchor)
    const to = items.findIndex((i) => i.path === clicked)
    if (from >= 0 && to >= 0) {
      const next = keys.toggle ? new Set(current) : new Set<string>()
      items.slice(Math.min(from, to), Math.max(from, to) + 1)
        .forEach((i) => next.add(i.path))
      return next
    }
  }
  if (!keys.toggle) return new Set([clicked])
  const next = new Set(current)
  if (!next.delete(clicked)) next.add(clicked)
  return next
}

export function parentOf(path: string): string {
  return path.slice(0, path.lastIndexOf('/')) || '/'
}

/** The next previewable item in a direction, or null at either end. */
export function neighbour<T extends Item>(
  items: T[], path: string, step: 1 | -1, wanted: (item: T) => boolean,
): T | null {
  let i = items.findIndex((item) => item.path === path)
  if (i < 0) return null
  for (i += step; i >= 0 && i < items.length; i += step) {
    if (wanted(items[i])) return items[i]
  }
  return null
}

/** A file to upload, and the folder it sits in relative to the drop. */
export interface PendingFile { file: File; relative: string }

/** Files picked with a folder input carry `webkitRelativePath`. */
export function fromInput(files: Iterable<File>): PendingFile[] {
  return Array.from(files, (file) => {
    const full = file.webkitRelativePath || ''
    return { file, relative: full.includes('/') ? full.slice(0, full.lastIndexOf('/')) : '' }
  })
}

/** Everything in a drag, walking into folders. */
export async function fromDrop(entries: FileSystemEntry[]): Promise<PendingFile[]> {
  const out: PendingFile[] = []
  async function walk(entry: FileSystemEntry, relative: string): Promise<void> {
    if (entry.isFile) {
      const file = await new Promise<File>((ok, no) =>
        (entry as FileSystemFileEntry).file(ok, no))
      out.push({ file, relative })
      return
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    const inside = relative ? `${relative}/${entry.name}` : entry.name
    // readEntries hands over at most 100 at a time, and says it is finished
    // with an empty batch.
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((ok, no) =>
        reader.readEntries(ok, no))
      if (batch.length === 0) return
      for (const child of batch) await walk(child, inside)
    }
  }
  for (const entry of entries) await walk(entry, '')
  return out
}

/**
 * The page address for a folder. Encoded piece by piece: a folder called
 * `50% off` or `C#` is otherwise cut short or cannot be opened at all.
 */
export function folderUrl(path: string): string {
  return '/files' + path.split('/').map(encodeURIComponent).join('/')
}

export function folderFromUrl(pathname: string): string {
  return pathname.replace(/^\/files/, '').replace(/\/+$/, '').split('/').map((part) => {
    try { return decodeURIComponent(part) } catch { return part }
  }).join('/')
}
