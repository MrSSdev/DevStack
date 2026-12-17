import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Menu } from '@base-ui/react/menu'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Ellipsis, ExternalLink, RefreshCw } from 'lucide-react'
import { Button } from './ui/button'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog'

export function Section({ title, children, action, context, refresh }: {
  title: string; children: ReactNode; action?: ReactNode; context?: string; refresh?: () => void
}) {
  return <section aria-label={title} className="min-w-0">
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
        <div className="min-w-0"><CardTitle aria-level={2}>{title}</CardTitle>
          {context && <p className="mt-1 text-xs wrap-anywhere text-muted-foreground">{context}</p>}
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-1">
          {refresh && <Button variant="ghost" size="icon" className="size-10" aria-label={'Odśwież ' + title} onClick={refresh}><RefreshCw /></Button>}
          {action}
        </div>
      </CardHeader>
      <CardContent className="space-y-2 text-sm wrap-anywhere">{children}</CardContent>
    </Card>
  </section>
}

type Option = { name: string; run?: () => void; href?: string; danger?: boolean } | false | undefined
export function Actions({ label, items }: { label: string; items: Option[] }) {
  return <Menu.Root>
    <Menu.Trigger aria-label={'Operacje · ' + label} render={<Button type="button" variant="ghost" size="icon" className="size-11" />}>
      <Ellipsis />
    </Menu.Trigger>
    <Menu.Portal>
      <Menu.Positioner align="end" sideOffset={4} className="z-50">
        <Menu.Popup className="max-h-[var(--available-height)] w-56 max-w-[calc(100vw-2rem)] overflow-auto rounded-lg border bg-card p-1 text-sm text-card-foreground shadow-lg">
          {items.map(item => item && <Menu.Item key={item.name} onClick={item.run}
            render={item.href ? <a href={item.href} target="_blank" rel="noopener noreferrer" /> : undefined}
            className={'flex min-h-11 cursor-pointer items-center justify-between gap-2 rounded-md px-2 py-1 outline-none data-highlighted:bg-secondary ' +
              (item.danger ? 'text-destructive' : '')}>
            {item.name}{item.href && <ExternalLink className="size-4" />}
          </Menu.Item>)}
        </Menu.Popup>
      </Menu.Positioner>
    </Menu.Portal>
  </Menu.Root>
}

export function Confirm({ title, children, close, confirm, label, danger, busy }: {
  title: string; children: ReactNode; close: () => void; confirm: () => void; label: string; danger?: boolean; busy?: boolean
}) {
  const cancel = useRef<HTMLButtonElement>(null)
  return <AlertDialog.Root open onOpenChange={open => { if (!open && !busy) close() }}>
    <AlertDialog.Portal>
      <AlertDialog.Backdrop className="fixed inset-0 z-[70] bg-black/50" />
      <AlertDialog.Popup initialFocus={cancel} className="fixed inset-0 z-[70] m-auto h-fit max-h-[90dvh] w-[calc(100%-2rem)] max-w-md space-y-3 overflow-y-auto rounded-xl border bg-card p-4 text-sm shadow-xl">
        <AlertDialog.Title className="font-semibold">{title}</AlertDialog.Title>
        <AlertDialog.Description render={<div />} className="space-y-2 wrap-anywhere text-muted-foreground">{children}</AlertDialog.Description>
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" ref={cancel} disabled={busy} onClick={close}>Anuluj</Button>
          <Button type="button" disabled={busy} variant={danger ? 'destructive' : 'default'} onClick={confirm}>{label}</Button>
        </div>
      </AlertDialog.Popup>
    </AlertDialog.Portal>
  </AlertDialog.Root>
}

export function Editor({ title, context, children, close, dirty, busy }: {
  title: string; context: string; children: ReactNode; close: () => void; dirty?: boolean; busy?: boolean
}) {
  const [discard, setDiscard] = useState(false)
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  return <Dialog open onOpenChange={next => { if (!next && !busy) { if (dirty) setDiscard(true); else close() } }}>
    <DialogContent className="max-w-lg grid-cols-[minmax(0,1fr)] gap-3 wrap-anywhere">
      <DialogHeader><DialogTitle>{title}</DialogTitle><DialogDescription>{context}</DialogDescription></DialogHeader>
      {children}
      {discard && <Confirm title="Porzucić zmiany?" close={() => setDiscard(false)} confirm={close} label="Porzuć" danger>
        Zamknięcie formularza usunie niezapisane dane.
      </Confirm>}
    </DialogContent>
  </Dialog>
}
