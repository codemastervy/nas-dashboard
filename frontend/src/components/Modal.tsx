import { ReactNode, useEffect, useRef } from 'react'

interface Props {
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
  actions?: ReactNode
}

export function Modal({ title, subtitle, onClose, children, actions }: Props) {
  const box = useRef<HTMLDivElement>(null)

  // Kept in a ref: onClose is a new function on every render of the page
  // behind, and re-running the effect would pull the cursor out of whatever
  // field is being typed in.
  const close = useRef(onClose)
  useEffect(() => { close.current = onClose })

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close.current() }
    document.addEventListener('keydown', onKey)
    // Focus the first control so the dialog is usable from the keyboard.
    box.current?.querySelector<HTMLElement>('input, select, textarea, button')?.focus()
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  return (
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal" ref={box} role="dialog" aria-modal="true" aria-label={title}>
        <h2>{title}</h2>
        {subtitle && <div className="sub">{subtitle}</div>}
        {children}
        {actions && <div className="modal-actions">{actions}</div>}
      </div>
    </div>
  )
}
