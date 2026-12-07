import * as React from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { cn } from '@/lib/utils'

const DialogContext = React.createContext({
  open: false,
  setOpen: () => {},
  titleId: undefined,
  descriptionId: undefined,
  registerTitle: () => () => {},
  registerDescription: () => () => {},
})

let activeModalCount = 0
let savedBodyOverflow = null

export function Dialog({ open, onOpenChange, children }) {
  const baseId = React.useId()
  const [hasTitle, setHasTitle] = React.useState(false)
  const [hasDescription, setHasDescription] = React.useState(false)
  const titleId = `${baseId}-title`
  const descriptionId = `${baseId}-desc`

  const registerTitle = React.useCallback(() => {
    setHasTitle(true)
    return () => setHasTitle(false)
  }, [])

  const registerDescription = React.useCallback(() => {
    setHasDescription(true)
    return () => setHasDescription(false)
  }, [])

  return (
    <DialogContext.Provider
      value={{
        open,
        setOpen: onOpenChange,
        titleId: hasTitle ? titleId : undefined,
        descriptionId: hasDescription ? descriptionId : undefined,
        rawTitleId: titleId,
        rawDescriptionId: descriptionId,
        registerTitle,
        registerDescription,
      }}
    >
      {children}
    </DialogContext.Provider>
  )
}

export function DialogTrigger({ children, asChild = false, ...props }) {
  const { setOpen } = React.useContext(DialogContext)
  return React.cloneElement(children, {
    onClick: (e) => {
      children.props.onClick?.(e)
      setOpen(true)
    },
    ...props,
  })
}

export function DialogContent({ className, children, showCloseButton = true, ...props }) {
  const { open, setOpen, titleId, descriptionId } = React.useContext(DialogContext)
  const [present, setPresent] = React.useState(open)
  const panel = React.useRef(null)

  React.useEffect(() => {
    if (open) { setPresent(true); return }
    const timer = setTimeout(() => setPresent(false), 180)
    return () => clearTimeout(timer)
  }, [open])

  React.useEffect(() => {
    if (!open) return
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') {
        setOpen(false)
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [open, setOpen])

  React.useEffect(() => {
    if (!open || !present) return
    const previous = document.activeElement
    if (activeModalCount === 0) {
      savedBodyOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
      const rootEl = document.getElementById('root')
      if (rootEl && !rootEl.contains(panel.current)) {
        rootEl.setAttribute('inert', '')
      }
    }
    activeModalCount += 1
    panel.current?.focus()
    const trapFocus = (event) => {
      if (event.key !== 'Tab') return
      const controls = [...(panel.current?.querySelectorAll('button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]') || [])].filter(el => el.getClientRects().length)
      const first = controls[0], last = controls[controls.length - 1]
      if (!first) { event.preventDefault(); return }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', trapFocus)
    return () => {
      activeModalCount = Math.max(0, activeModalCount - 1)
      if (activeModalCount === 0) {
        document.body.style.overflow = savedBodyOverflow ?? ''
        savedBodyOverflow = null
        const rootEl = document.getElementById('root')
        rootEl?.removeAttribute('inert')
      }
      document.removeEventListener('keydown', trapFocus)
      previous?.focus?.()
    }
  }, [open, present])

  if (!open && !present) return null

  return createPortal(
    <div data-closing={!open} inert={!open ? "" : undefined} className="dialog-presence fixed inset-0 z-50 flex items-center justify-center p-4 sm:p-6 overflow-y-auto">
      {/* Backdrop */}
      <div
        className="fixed inset-0 glass-overlay"
        onClick={() => setOpen(false)}
      />

      {/* Modal Card */}
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={props['aria-label'] || props['aria-labelledby'] ? props['aria-labelledby'] : titleId}
        aria-describedby={props['aria-describedby'] ?? descriptionId}
        tabIndex={-1}
        className={cn(
          'glass-dialog relative z-50 w-full max-w-lg rounded-2xl border p-6',
          className
        )}
        {...props}
      >
        {showCloseButton && (
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="absolute right-4 top-4 rounded-lg p-1.5 min-h-[36px] min-w-[36px] inline-flex items-center justify-center text-ink-secondary hover:bg-surface-muted hover:text-ink-primary transition-colors cursor-pointer"
            title="Close"
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        )}
        {children}
      </div>
    </div>,
    document.body
  )
}

export function DialogHeader({ className, ...props }) {
  return (
    <div
      className={cn('flex flex-col space-y-1.5 text-left mb-4', className)}
      {...props}
    />
  )
}

export function DialogTitle({ className, id, ...props }) {
  const { rawTitleId, registerTitle } = React.useContext(DialogContext)
  React.useEffect(() => registerTitle(), [registerTitle])
  return (
    <h3
      id={id || rawTitleId}
      className={cn('text-lg font-bold text-ink-primary tracking-tight', className)}
      {...props}
    />
  )
}

export function DialogDescription({ className, id, ...props }) {
  const { rawDescriptionId, registerDescription } = React.useContext(DialogContext)
  React.useEffect(() => registerDescription(), [registerDescription])
  return (
    <p
      id={id || rawDescriptionId}
      className={cn('text-sm text-ink-secondary leading-relaxed', className)}
      {...props}
    />
  )
}

export function DialogFooter({ className, ...props }) {
  return (
    <div
      className={cn('flex flex-col-reverse sm:flex-row sm:justify-end sm:space-x-2 mt-6 pt-4 border-t border-border', className)}
      {...props}
    />
  )
}

