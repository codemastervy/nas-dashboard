import { useCallback, useEffect, useState } from 'react'
import { TopBar } from '../App'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { useToast } from '../components/Toast'
import { api, TrashItem } from '../lib/api'
import { bytes, iconFor, when } from '../lib/format'

export function Trash({ onMenu }: { onMenu: () => void }) {
  const [items, setItems] = useState<TrashItem[]>([])
  const [days, setDays] = useState(0)
  const [loading, setLoading] = useState(true)
  const [confirm, setConfirm] = useState<TrashItem | 'all' | null>(null)
  const toast = useToast()

  const load = useCallback(async () => {
    try {
      const result = await api.trash()
      setItems(result.items); setDays(result.days)
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Could not open the trash', 'error')
    } finally { setLoading(false) }
  }, [toast])

  useEffect(() => { void load() }, [load])

  async function act(work: () => Promise<string>) {
    try { toast(await work(), 'ok') }
    catch (e) { toast(e instanceof Error ? e.message : 'That did not work', 'error') }
    void load()
  }

  return (
    <>
      <TopBar title="Trash" onMenu={onMenu}>
        <button className="btn sm danger" disabled={!items.length}
                onClick={() => setConfirm('all')}>Empty trash</button>
      </TopBar>

      <div className="content">
        <div className="notice">
          Deleted files wait here, on the drive they came from, and still take
          up space.{' '}
          {days > 0 ? `They are removed for good after ${days} days.`
            : 'They stay until you empty the trash.'}
        </div>

        {loading ? <div className="empty"><span className="spin" /></div>
          : items.length === 0 ? (
            <div className="empty">
              <span className="glyph"><Icon name="trash" size={30} /></span>
              The trash is empty.
            </div>
          ) : (
            <div className="card" style={{ padding: 0, overflowX: 'auto' }}>
              <table className="table">
                <thead><tr><th>Name</th><th>Came from</th><th>Size</th><th>Deleted</th><th></th></tr></thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.id}>
                      <td><div className="row"><Icon name={iconFor(item)} /><strong>{item.name}</strong></div></td>
                      <td className="mono">{item.path.slice(0, item.path.lastIndexOf('/'))}</td>
                      <td className="hint">{bytes(item.size)}</td>
                      <td className="hint">{when(item.deleted_at)}</td>
                      <td>
                        <div className="row">
                          <button className="btn sm" onClick={() => void act(async () =>
                            `Restored to ${(await api.restore(item)).path}`)}>Restore</button>
                          <button className="btn sm danger" onClick={() => setConfirm(item)}>Delete</button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </div>

      {confirm && (
        <Modal title={confirm === 'all' ? `Delete ${items.length} item(s) for good?`
          : `Delete “${confirm.name}” for good?`}
               subtitle="This cannot be undone."
               onClose={() => setConfirm(null)}
               actions={<>
                 <button className="btn" onClick={() => setConfirm(null)}>Cancel</button>
                 <button className="btn danger" onClick={() => {
                   const what = confirm
                   setConfirm(null)
                   void act(async () => {
                     if (what === 'all') return `Deleted ${(await api.emptyTrash()).purged} item(s)`
                     await api.purge(what)
                     return 'Deleted'
                   })
                 }}>Delete</button>
               </>}>{null}</Modal>
      )}
    </>
  )
}
