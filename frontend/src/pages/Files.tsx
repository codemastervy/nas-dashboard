import { Icon } from '../components/Icon'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { TopBar } from '../App'
import { api, downloadZip, Entry, Listing, Properties, Share, ShareEffect, uploadFile, Volume } from '../lib/api'
import {
  folderFromUrl, folderUrl, fromDrop, fromInput, neighbour, nextSelection,
  parentOf, PendingFile,
} from '../lib/files'
import { bytes, fileDate, iconFor, previewKind } from '../lib/format'
import { ContextMenu, MenuItem, useLongPress } from '../components/ContextMenu'
import { Modal } from '../components/Modal'
import { ShareDialog } from '../components/ShareDialog'
import { useToast } from '../components/Toast'

type SortKey = 'name' | 'size' | 'modified' | 'type'
type ViewMode = 'list' | 'grid'

interface Upload { id: number; name: string; progress: number; error?: string }

export function Files({ onMenu }: { onMenu: () => void }) {
  const navigate = useNavigate()
  const location = useLocation()

  // The browsed path lives in the URL, so a deep link and the browser's back
  // button both work the way people expect.
  const path = folderFromUrl(location.pathname)

  const [volumes, setVolumes] = useState<Volume[]>([])
  const [listing, setListing] = useState<Listing | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [view, setView] = useState<ViewMode>(
    () => (localStorage.getItem('nasdash-view') as ViewMode) ?? 'list')
  const [sortKey, setSortKey] = useState<SortKey>(
    () => (localStorage.getItem('nasdash-sort') as SortKey) ?? 'name')
  const [ascending, setAscending] = useState(
    () => localStorage.getItem('nasdash-asc') !== 'false')
  const [showHidden, setShowHidden] = useState(false)

  const [query, setQuery] = useState('')
  const [searching, setSearching] = useState(false)

  const [menu, setMenu] = useState<{ x: number; y: number; entry: Entry | null } | null>(null)
  const [renaming, setRenaming] = useState<Entry | null>(null)
  const [newFolder, setNewFolder] = useState(false)
  const [sharing, setSharing] = useState<{ path: string; name: string; existing?: Share } | null>(null)
  const [preview, setPreview] = useState<Entry | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<string[] | null>(null)
  const [clipboard, setClipboard] = useState<{ mode: 'copy' | 'cut'; paths: string[] } | null>(null)
  const [uploads, setUploads] = useState<Upload[]>([])

  const [permanent, setPermanent] = useState(false)
  const [properties, setProperties] = useState<Entry | null>(null)
  const [dragging, setDragging] = useState(false)
  const anchor = useRef<string | null>(null)
  // Only the newest request may fill the list; a slow folder opened before
  // this one would otherwise replace it.
  const request = useRef(0)

  const fileInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)
  const toast = useToast()

  useEffect(() => { localStorage.setItem('nasdash-view', view) }, [view])
  useEffect(() => { localStorage.setItem('nasdash-sort', sortKey) }, [sortKey])
  useEffect(() => { localStorage.setItem('nasdash-asc', String(ascending)) }, [ascending])

  const loadVolumes = useCallback(() => {
    api.volumes().then((r) => setVolumes(r.volumes)).catch((e) => setError(e.message))
  }, [])

  const load = useCallback(async (search = '') => {
    const mine = ++request.current
    if (!path) { setListing(null); setLoading(false); return }
    setLoading(true); setError(null); setSearching(!!search)
    try {
      const result = search ? await api.search(path, search, showHidden)
        : await api.list(path, showHidden)
      if (mine === request.current) setListing(result)
    } catch (e) {
      if (mine !== request.current) return
      setError(e instanceof Error ? e.message : 'Could not open this folder')
      setListing(null)
    } finally { if (mine === request.current) setLoading(false) }
  }, [path, showHidden])

  useEffect(() => { loadVolumes() }, [loadVolumes])
  useEffect(() => { void load(); setSelected(new Set()); setQuery('') }, [load])

  /** Show the folder, or the search, as it is now. */
  const reload = () => void load(query.trim())

  // Debounced recursive search, so typing doesn't fire a walk per keystroke.
  useEffect(() => {
    if (!query.trim() || !path) { if (searching) void load(); return }
    const handle = window.setTimeout(() => void load(query.trim()), 320)
    return () => window.clearTimeout(handle)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query])

  const go = (to: string) => navigate(folderUrl(to))

  const entries = useMemo(() => {
    const list = [...(listing?.entries ?? [])]
    const direction = ascending ? 1 : -1
    list.sort((a, b) => {
      // Folders always lead, regardless of sort key or direction -- this is
      // what every file manager does and what people expect.
      if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1
      switch (sortKey) {
        case 'size': return direction * ((a.size ?? 0) - (b.size ?? 0))
        case 'modified': return direction * (a.modified - b.modified)
        case 'type': {
          const ax = a.name.split('.').pop() ?? ''
          const bx = b.name.split('.').pop() ?? ''
          return direction * ax.localeCompare(bx)
        }
        default:
          return direction * a.name.localeCompare(b.name, undefined, { numeric: true })
      }
    })
    return list
  }, [listing, sortKey, ascending])

  function select(clicked: string, e: React.MouseEvent) {
    setSelected((current) => nextSelection(entries, current, anchor.current, clicked,
      { toggle: e.metaKey || e.ctrlKey, range: e.shiftKey }))
    if (!e.shiftKey) anchor.current = clicked
  }

  function open(entry: Entry) {
    if (entry.is_dir) { go(entry.path); return }
    if (previewKind(entry.name)) { setPreview(entry); return }
    window.location.href = api.downloadUrl(entry.path)
  }

  // ------------------------------------------------------------ operations

  function download(paths: string[]) {
    const only = paths.length === 1 ? entries.find((x) => x.path === paths[0]) : undefined
    if (only && !only.is_dir) window.location.href = api.downloadUrl(only.path)
    else downloadZip(paths)
  }

  function hold(mode: 'copy' | 'cut', paths: string[]) {
    setClipboard({ mode, paths })
    toast(`${paths.length} item(s) ready to ${mode === 'copy' ? 'paste' : 'move'}`)
  }

  /** Say so when a share was changed along with its folder. */
  function tellShares(effect: ShareEffect, verb: string) {
    if (effect.share_error) toast(`Shares were not updated: ${effect.share_error}`, 'error')
    else if (effect.shares_changed.length) toast(`${verb}: ${effect.shares_changed.join(', ')}`)
  }

  async function doDelete(paths: string[], forGood: boolean) {
    try {
      const result = await api.remove(paths, forGood)
      tellShares(result, 'No longer shared')
      if (result.failed.length) {
        toast(`${result.failed.length} item(s) could not be deleted: ${result.failed[0].error}`, 'error')
      }
      if (result.deleted.length) toast(`${forGood ? 'Deleted' : 'Moved to trash:'} ${result.deleted.length} item(s)`, 'ok')
      setSelected(new Set()); reload(); loadVolumes()
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Delete failed', 'error')
    }
  }

  async function paste() {
    if (!clipboard || !path) return
    try {
      let failed
      if (clipboard.mode === 'copy') failed = (await api.copy(clipboard.paths, path)).failed
      else {
        const result = await api.move(clipboard.paths, path)
        failed = result.failed
        tellShares(result, 'Share updated')
      }
      if (failed.length) toast(`${failed.length} item(s) failed: ${failed[0].error}`, 'error')
      else toast(clipboard.mode === 'copy' ? 'Copied' : 'Moved', 'ok')
      if (clipboard.mode === 'cut') setClipboard(null)
      reload(); loadVolumes()
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Paste failed', 'error')
    }
  }

  async function handleFiles(files: PendingFile[]) {
    if (!path) return
    for (const { file, relative } of files) {
      const id = Date.now() + Math.random()
      setUploads((u) => [...u, { id, name: file.name, progress: 0 }])
      try {
        await uploadFile(path, file, relative, (fraction) => {
          setUploads((u) => u.map((x) => x.id === id ? { ...x, progress: fraction } : x))
        })
        setUploads((u) => u.filter((x) => x.id !== id))
      } catch (e) {
        setUploads((u) => u.map((x) => x.id === id
          ? { ...x, error: e instanceof Error ? e.message : 'failed' } : x))
        toast(`${file.name}: ${e instanceof Error ? e.message : 'upload failed'}`, 'error')
      }
    }
    reload(); loadVolumes()
  }

  function onDrop(e: React.DragEvent) {
    e.preventDefault()
    setDragging(false)
    if (!path) return
    // Must be read now; the list is emptied as soon as this handler returns.
    const dropped = Array.from(e.dataTransfer.items)
      .map((item) => item.webkitGetAsEntry()).filter((x) => x !== null)
    const work = dropped.length ? fromDrop(dropped)
      : Promise.resolve(fromInput(e.dataTransfer.files))
    work.then(handleFiles).catch(() => toast('Could not read what was dropped', 'error'))
  }

  // ------------------------------------------------------------ keyboard

  function onKey(e: KeyboardEvent) {
    const target = e.target as HTMLElement
    // Not while typing, and not behind a dialog.
    if (!path || target.closest('input, textarea, select')
        || document.querySelector('.overlay')) return
    const chosen = [...selected]
    const command = e.ctrlKey || e.metaKey
    const one = chosen.length === 1 ? entries.find((x) => x.path === chosen[0]) : undefined

    if (command && !e.shiftKey && !e.altKey) {
      // Copying text the user highlighted stays a text copy.
      if (e.key === 'c' && chosen.length && !window.getSelection()?.toString()) hold('copy', chosen)
      else if (e.key === 'x' && chosen.length) hold('cut', chosen)
      else if (e.key === 'v' && clipboard) void paste()
      else if (e.key === 'a') setSelected(new Set(entries.map((x) => x.path)))
      else return
    } else if (command) return
    else if (e.key === 'Delete' && chosen.length) askDelete(chosen)
    else if (e.key === 'F2' && one) setRenaming(one)
    else if (e.key === 'Enter' && one && !target.closest('button, a')) open(one)
    else if (e.key === 'Backspace') go(parentOf(path).replace(/^\/$/, ''))
    else if (e.key === 'Escape' && chosen.length) setSelected(new Set())
    else return
    e.preventDefault()
  }
  const keyHandler = useRef(onKey)
  useEffect(() => { keyHandler.current = onKey })
  useEffect(() => {
    const listener = (e: KeyboardEvent) => keyHandler.current(e)
    document.addEventListener('keydown', listener)
    return () => document.removeEventListener('keydown', listener)
  }, [])

  function askDelete(paths: string[]) {
    setPermanent(false)
    setConfirmDelete(paths)
  }

  // ------------------------------------------------------------ menu

  function menuItems(entry: Entry | null): MenuItem[] {
    const targets = entry
      ? (selected.has(entry.path) ? [...selected] : [entry.path])
      : [...selected]

    if (!entry) {
      return [
        { label: 'New folder', icon: 'folder-plus', onSelect: () => setNewFolder(true) },
        { label: 'Upload files', icon: 'upload', onSelect: () => fileInput.current?.click() },
        { label: 'Upload a folder', icon: 'folder', onSelect: () => folderInput.current?.click() },
        {
          label: clipboard ? `Paste ${clipboard.paths.length} item(s)` : 'Paste',
          icon: 'clipboard', disabled: !clipboard, separatorBefore: true,
          onSelect: () => void paste(),
        },
        { label: 'Refresh', icon: 'refresh', onSelect: reload },
      ]
    }

    const items: MenuItem[] = []

    if (entry.is_dir) {
      items.push(entry.share
        ? {
          label: `Edit share “${entry.share.name}”`, icon: 'link',
          onSelect: () => setSharing({ path: entry.path, name: entry.name }),
        }
        : {
          label: 'Share via SMB…', icon: 'link',
          onSelect: () => setSharing({ path: entry.path, name: entry.name }),
        })
      items.push({ label: 'Open', icon: 'folder-open', onSelect: () => open(entry) },
        { label: targets.length > 1 ? `Download ${targets.length} as .zip` : 'Download as .zip',
          icon: 'download', onSelect: () => download(targets) })
    } else {
      items.push({
        label: targets.length > 1 ? `Download ${targets.length} as .zip` : 'Download',
        icon: 'download', onSelect: () => download(targets),
      })
      if (previewKind(entry.name)) {
        items.push({ label: 'Preview', icon: 'eye', onSelect: () => setPreview(entry) })
      }
    }

    items.push(
      { label: 'Rename', icon: 'pencil', separatorBefore: true, disabled: targets.length > 1, onSelect: () => setRenaming(entry) },
      { label: `Copy${targets.length > 1 ? ` (${targets.length})` : ''}`, icon: 'copy', onSelect: () => hold('copy', targets) },
      { label: `Cut${targets.length > 1 ? ` (${targets.length})` : ''}`, icon: 'scissors', onSelect: () => hold('cut', targets) },
      { label: 'Properties', icon: 'file-text', disabled: targets.length > 1, onSelect: () => setProperties(entry) },
      { label: `Delete${targets.length > 1 ? ` (${targets.length})` : ''}`, icon: 'trash', danger: true, separatorBefore: true, onSelect: () => askDelete(targets) },
    )
    return items
  }

  // ------------------------------------------------------------ render

  const crumbs = path.split('/').filter(Boolean)

  return (
    <>
      <TopBar title="Files" onMenu={onMenu}>
        <div className="row">
          <button className={`btn sm ${view === 'list' ? 'primary' : ''}`}
                  onClick={() => setView('list')} title="List view"><Icon name="list" /></button>
          <button className={`btn sm ${view === 'grid' ? 'primary' : ''}`}
                  onClick={() => setView('grid')} title="Grid view"><Icon name="grid" /></button>
        </div>
      </TopBar>

      <div className={`content ${dragging ? 'dropping' : ''}`}
           onDragOver={(e) => {
             if (!path || !e.dataTransfer.types.includes('Files')) return
             e.preventDefault(); setDragging(true)
           }}
           onDragLeave={(e) => {
             if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false)
           }}
           onDrop={onDrop}
           onContextMenu={(e) => {
             // On the list of drives there is no folder to act on.
             if (!path || (e.target as HTMLElement).closest('.file-row, .file-tile')) return
             e.preventDefault()
             setMenu({ x: e.clientX, y: e.clientY, entry: null })
           }}>

        {/* ------------------------------------------------ volumes */}
        {!path && (
          <>
            <div className="card-head"><span className="card-title">Drives</span></div>
            {volumes.length === 0 ? (
              <div className="empty">
                <span className="glyph"><Icon name="drive" size={30} /></span>
                No drives are mounted into the container.<br />
                <span className="hint">
                  Map each disk under <span className="mono">volumes:</span> to a path
                  inside <span className="mono">/mnt/storage/</span>, then restart.
                </span>
              </div>
            ) : (
              <div className="grid">
                {volumes.map((v) => {
                  const percent = v.total ? ((v.used ?? 0) / v.total) * 100 : 0
                  return (
                    <button key={v.name} className="card" style={{ textAlign: 'left', cursor: 'pointer' }}
                            onClick={() => go(v.path)}>
                      <div className="row">
                        <Icon name="drive" size={22} />
                        <strong>{v.name}</strong>
                        <span className="spacer" />
                        {v.has_shares && <span className="badge accent">shared</span>}
                        {!v.writable && <span className="badge warn">read-only</span>}
                      </div>
                      <div className={`bar ${percent > 92 ? 'danger' : percent > 80 ? 'warn' : ''}`}>
                        <span style={{ width: `${percent}%` }} />
                      </div>
                      <div className="metric-sub">
                        {bytes(v.free)} free of {bytes(v.total)}
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </>
        )}

        {/* ------------------------------------------------ browser */}
        {path && (
          <>
            <div className="browser-bar">
              <div className="crumbs">
                <button className="crumb" onClick={() => go('')}>Drives</button>
                {crumbs.map((part, i) => {
                  const target = '/' + crumbs.slice(0, i + 1).join('/')
                  const isLast = i === crumbs.length - 1
                  return (
                    <span key={target} className="row" style={{ gap: 3 }}>
                      <span className="crumb-sep">/</span>
                      <button className={`crumb ${isLast ? 'current' : ''}`}
                              onClick={() => go(target)}>{part}</button>
                    </span>
                  )
                })}
              </div>

              <span className="spacer" />

              <input className="input" style={{ width: 190 }} placeholder="Search this folder…"
                     value={query} onChange={(e) => setQuery(e.target.value)} />

              <select className="select" style={{ width: 'auto' }} value={sortKey}
                      onChange={(e) => setSortKey(e.target.value as SortKey)}>
                <option value="name">Name</option>
                <option value="modified">Date modified</option>
                <option value="size">Size</option>
                <option value="type">Type</option>
              </select>
              <button className="btn sm" onClick={() => setAscending((a) => !a)}
                      title={ascending ? 'Ascending' : 'Descending'}>
                {ascending ? '↑' : '↓'}
              </button>

              <button className="btn sm" onClick={() => setShowHidden((h) => !h)}
                      title="Toggle hidden files">{showHidden ? <Icon name="eye" /> : <Icon name="eye-off" />}</button>
              <button className="btn sm" onClick={() => setNewFolder(true)}>New folder</button>
              <button className="btn sm primary" onClick={() => fileInput.current?.click()}>Upload</button>
              <input ref={fileInput} type="file" multiple hidden
                     onChange={(e) => { void handleFiles(fromInput(e.target.files ?? [])); e.target.value = '' }} />
              <input ref={(el) => { folderInput.current = el; el?.setAttribute('webkitdirectory', '') }}
                     type="file" hidden
                     onChange={(e) => { void handleFiles(fromInput(e.target.files ?? [])); e.target.value = '' }} />
            </div>

            {uploads.length > 0 && (
              <div className="card" style={{ marginBottom: 14 }}>
                <div className="card-head">
                  <span className="card-title">Uploading</span>
                  <span className="spacer" />
                  {uploads.some((u) => u.error) && (
                    <button className="btn sm" onClick={() => setUploads((u) => u.filter((x) => !x.error))}>
                      Clear failed
                    </button>
                  )}
                </div>
                <div className="stack">
                  {uploads.map((u) => (
                    <div key={u.id}>
                      <div className="row">
                        <span className="truncate" style={{ fontSize: 13 }}>{u.name}</span>
                        <span className="spacer" />
                        <span className="metric-sub">
                          {u.error ? <span style={{ color: 'var(--danger)' }}>{u.error}</span>
                            : `${Math.round(u.progress * 100)}%`}
                        </span>
                      </div>
                      <div className="progress-strip">
                        <span style={{ width: `${u.progress * 100}%` }} />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {selected.size > 0 && (
              <div className="selection-bar">
                <strong>{selected.size} selected</strong>
                <span className="spacer" />
                <button className="btn sm" onClick={() => download([...selected])}>Download</button>
                <button className="btn sm" onClick={() => hold('copy', [...selected])}>Copy</button>
                <button className="btn sm" onClick={() => hold('cut', [...selected])}>Cut</button>
                {clipboard && <button className="btn sm" onClick={() => void paste()}>Paste here</button>}
                <button className="btn sm danger" onClick={() => askDelete([...selected])}>Delete</button>
                <button className="btn sm ghost" onClick={() => setSelected(new Set())}>Clear</button>
              </div>
            )}

            {error && <div className="notice danger">{error}</div>}
            {searching && listing?.truncated && (
              <div className="notice warn">Showing the first {listing.entries.length} matches.</div>
            )}

            {!!listing?.unreadable_names && (
              <div className="notice warn">
                {listing.unreadable_names} item(s) are not shown because their
                names are not valid UTF-8. Rename them on the server to see them here.
              </div>
            )}

            {loading ? (
              <div className="empty"><span className="spin" /></div>
            ) : entries.length === 0 ? (
              <div className="empty">
                <span className="glyph">{searching ? <Icon name="search" size={30} /> : <Icon name="folder-open" size={30} />}</span>
                {searching ? 'Nothing matched that search.' : 'This folder is empty.'}
              </div>
            ) : view === 'list' ? (
              <div className="file-list">
                {entries.map((entry) => (
                  <FileRow key={entry.path} entry={entry}
                           selected={selected.has(entry.path)}
                           onOpen={() => open(entry)}
                           onSelect={(e) => select(entry.path, e)}
                           onMenu={(x, y) => setMenu({ x, y, entry })} />
                ))}
              </div>
            ) : (
              <div className="file-grid">
                {entries.map((entry) => (
                  <FileTile key={entry.path} entry={entry}
                            selected={selected.has(entry.path)}
                            onOpen={() => open(entry)}
                            onSelect={(e) => select(entry.path, e)}
                            onMenu={(x, y) => setMenu({ x, y, entry })} />
                ))}
              </div>
            )}
          </>
        )}
      </div>

      {/* ------------------------------------------------ overlays */}

      {menu && (
        <ContextMenu x={menu.x} y={menu.y} items={menuItems(menu.entry)}
                     onClose={() => setMenu(null)} />
      )}

      {newFolder && (
        <NamePrompt title="New folder" label="Folder name" initial="New folder"
                    confirmLabel="Create"
                    onClose={() => setNewFolder(false)}
                    onSubmit={async (name) => {
                      try { await api.mkdir(path, name); toast('Folder created', 'ok'); reload() }
                      catch (e) { toast(e instanceof Error ? e.message : 'Could not create folder', 'error') }
                      setNewFolder(false)
                    }} />
      )}

      {renaming && (
        <NamePrompt title="Rename" label="New name" initial={renaming.name}
                    confirmLabel="Rename"
                    onClose={() => setRenaming(null)}
                    onSubmit={async (name) => {
                      try {
                        tellShares(await api.rename(renaming.path, name), 'Share updated')
                        toast('Renamed', 'ok'); setSelected(new Set()); reload()
                      }
                      catch (e) { toast(e instanceof Error ? e.message : 'Could not rename', 'error') }
                      setRenaming(null)
                    }} />
      )}

      {sharing && (
        <ShareDialog path={sharing.path} suggestedName={sharing.name.replace(/[^\w.-]+/g, '-')}
                     onClose={() => setSharing(null)}
                     onDone={() => { setSharing(null); reload(); loadVolumes() }} />
      )}

      {confirmDelete && (
        <Modal title={`Delete ${confirmDelete.length} item${confirmDelete.length === 1 ? '' : 's'}?`}
               subtitle={permanent ? 'This removes them from the disk. It cannot be undone.'
                 : 'They go to the trash, where you can restore them.'}
               onClose={() => setConfirmDelete(null)}
               actions={<>
                 <button className="btn" onClick={() => setConfirmDelete(null)}>Cancel</button>
                 <button className="btn danger" onClick={() => { void doDelete(confirmDelete, permanent); setConfirmDelete(null) }}>
                   Delete
                 </button>
               </>}>
          <ul className="mono" style={{ margin: 0, paddingLeft: 18, maxHeight: 200, overflow: 'auto' }}>
            {confirmDelete.slice(0, 20).map((p) => <li key={p}>{p}</li>)}
            {confirmDelete.length > 20 && <li>…and {confirmDelete.length - 20} more</li>}
          </ul>
          <label className="check" style={{ marginTop: 12 }}>
            <input type="checkbox" checked={permanent}
                   onChange={(e) => setPermanent(e.target.checked)} />
            <span>Skip the trash and free the space now</span>
          </label>
        </Modal>
      )}

      {preview && (
        <PreviewModal key={preview.path} entry={preview} onClose={() => setPreview(null)}
                      previous={neighbour(entries, preview.path, -1, (x) => !x.is_dir && !!previewKind(x.name))}
                      next={neighbour(entries, preview.path, 1, (x) => !x.is_dir && !!previewKind(x.name))}
                      onShow={setPreview} />
      )}
      {properties && <PropertiesModal entry={properties} onClose={() => setProperties(null)} />}
    </>
  )
}

// ------------------------------------------------------------------ pieces

function FileRow({ entry, selected, onOpen, onSelect, onMenu }: {
  entry: Entry; selected: boolean
  onOpen: () => void; onSelect: (e: React.MouseEvent) => void
  onMenu: (x: number, y: number) => void
}) {
  const press = useLongPress(onMenu)
  return (
    <div className={`file-row ${selected ? 'selected' : ''}`} {...press}
         onClick={onSelect}
         onDoubleClick={onOpen}>
      <Icon name={iconFor(entry)} size={17} />
      <span className="name">
        <button onClick={(e) => { e.stopPropagation(); onOpen() }}>{entry.name}</button>
        {entry.share && <span className="badge accent" title={`Shared as ${entry.share.name}`}><Icon name="link" size={12} /> {entry.share.name}</span>}
        {entry.is_symlink && <span className="badge">link</span>}
      </span>
      <span className="size">{entry.is_dir ? '—' : bytes(entry.size)}</span>
      <span className="date">{fileDate(entry.modified)}</span>
      <button className="btn ghost icon" onClick={(e) => { e.stopPropagation(); onMenu(e.clientX, e.clientY) }}
              aria-label={`Actions for ${entry.name}`}>⋯</button>
    </div>
  )
}

function FileTile({ entry, selected, onOpen, onSelect, onMenu }: {
  entry: Entry; selected: boolean
  onOpen: () => void; onSelect: (e: React.MouseEvent) => void
  onMenu: (x: number, y: number) => void
}) {
  const press = useLongPress(onMenu)
  return (
    <div className={`file-tile ${selected ? 'selected' : ''}`} {...press}
         onClick={onSelect}
         onDoubleClick={onOpen}>
      <div className="glyph"><Icon name={iconFor(entry)} size={30} /></div>
      <div className="label">{entry.name}</div>
      {entry.share && <div className="badge accent" style={{ marginTop: 6 }}><Icon name="link" size={12} /></div>}
    </div>
  )
}

function NamePrompt({ title, label, initial, confirmLabel, onClose, onSubmit }: {
  title: string; label: string; initial: string; confirmLabel: string
  onClose: () => void; onSubmit: (name: string) => void
}) {
  const [value, setValue] = useState(initial)
  return (
    <Modal title={title} onClose={onClose}
           actions={<>
             <button className="btn" onClick={onClose}>Cancel</button>
             <button className="btn primary" disabled={!value.trim()}
                     onClick={() => onSubmit(value.trim())}>{confirmLabel}</button>
           </>}>
      <div className="field">
        <label htmlFor="name-input">{label}</label>
        <input id="name-input" className="input" value={value} autoFocus
               onChange={(e) => setValue(e.target.value)}
               onKeyDown={(e) => { if (e.key === 'Enter' && value.trim()) onSubmit(value.trim()) }} />
      </div>
    </Modal>
  )
}

function PropertiesModal({ entry, onClose }: { entry: Entry; onClose: () => void }) {
  const [info, setInfo] = useState<Properties | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    api.properties(entry.path).then(setInfo)
      .catch((e) => setError(e instanceof Error ? e.message : 'Could not read this item'))
  }, [entry.path])
  const rows: Array<[string, string]> = info ? [
    ['Folder', parentOf(info.path)],
    ['Size', `${info.partial ? 'more than ' : ''}${bytes(info.size)}`],
    ...(info.is_dir ? [['Contains', `${info.files} file(s), ${info.folders} folder(s)`] as [string, string]] : []),
    ['Changed', new Date(info.modified * 1000).toLocaleString()],
    ['Permissions', info.mode],
  ] : []
  return (
    <Modal title={entry.name} onClose={onClose}
           actions={<button className="btn primary" onClick={onClose}>Close</button>}>
      {error ? <div className="notice danger">{error}</div>
        : !info ? <span className="spin" />
          : (
            <table className="table"><tbody>
              {rows.map(([label, value]) => (
                <tr key={label}><td className="hint">{label}</td><td>{value}</td></tr>
              ))}
            </tbody></table>
          )}
    </Modal>
  )
}

function PreviewModal({ entry, previous, next, onShow, onClose }: {
  entry: Entry; previous: Entry | null; next: Entry | null
  onShow: (entry: Entry) => void; onClose: () => void
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // The arrows seek inside a video or audio player.
      if ((e.target as HTMLElement).closest('video, audio')) return
      if (e.key === 'ArrowLeft' && previous) onShow(previous)
      if (e.key === 'ArrowRight' && next) onShow(next)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [previous, next, onShow])
  const kind = previewKind(entry.name)
  const url = api.downloadUrl(entry.path, true)
  const [text, setText] = useState<string | null>(null)

  useEffect(() => {
    if (kind !== 'text') return
    // Cap the fetch: a multi-gigabyte log must not be pulled into the tab.
    if (entry.size === 0) { setText('(empty file)'); return }
    fetch(url, { credentials: 'same-origin', headers: { Range: `bytes=0-${512 * 1024 - 1}` } })
      .then((r) => { if (!r.ok) throw new Error(); return r.text() })
      .then(setText)
      .catch(() => setText('Could not read this file.'))
  }, [url, kind, entry.size])

  return (
    <Modal title={entry.name} subtitle={bytes(entry.size)} onClose={onClose}
           actions={<>
             <button className="btn" disabled={!previous} onClick={() => previous && onShow(previous)}>Previous</button>
             <button className="btn" disabled={!next} onClick={() => next && onShow(next)}>Next</button>
             <a className="btn" href={api.downloadUrl(entry.path)}>Download</a>
             <button className="btn primary" onClick={onClose}>Close</button>
           </>}>
      <div style={{ display: 'grid', placeItems: 'center', minHeight: 120 }}>
        {kind === 'image' && <img src={url} alt={entry.name} style={{ maxWidth: '100%', maxHeight: '58vh', borderRadius: 8 }} />}
        {kind === 'video' && <video src={url} controls style={{ maxWidth: '100%', maxHeight: '58vh', borderRadius: 8 }} />}
        {kind === 'audio' && <audio src={url} controls style={{ width: '100%' }} />}
        {kind === 'pdf' && <iframe src={url} title={entry.name} style={{ width: '100%', height: '58vh', border: 0, borderRadius: 8 }} />}
        {kind === 'text' && (
          <pre className="mono" style={{
            width: '100%', maxHeight: '58vh', overflow: 'auto', margin: 0,
            background: 'var(--bg-inset)', padding: 12, borderRadius: 8,
            whiteSpace: 'pre-wrap', wordBreak: 'break-word',
          }}>{text ?? 'Loading…'}</pre>
        )}
      </div>
    </Modal>
  )
}
