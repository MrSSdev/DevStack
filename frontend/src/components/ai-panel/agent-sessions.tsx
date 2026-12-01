import { useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Square } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { PanelMessage, ReadNotice, StateBadge, type PanelList } from './panel-state'

const sessionLabels = {
  reserved: 'Zarezerwowana',
  authorized: 'Oczekuje na uruchomienie',
  starting: 'Uruchamianie',
  running: 'Działa',
  stopping: 'Zatrzymywanie',
  finished: 'Zakończona',
  failed: 'Niepowodzenie',
  recovery_required: 'Wymaga odzyskania',
  unknown: 'Stan nieznany',
}

type SessionState = keyof typeof sessionLabels

type StopState =
  | { state: 'available' | 'pending' }
  | { state: 'unavailable'; message?: string }
  | { state: 'error'; message?: string; canRetry: boolean }

export type AiSession = {
  id: string
  agentName: string
  projectName: string
  state: SessionState
  stop: StopState
}

export type AgentSessionsProps = {
  sessions: PanelList<AiSession>
  onRequestStop?: (sessionId: string) => void
}

function canStop({ state, stop }: AiSession) {
  return (stop.state === 'available' || (stop.state === 'error' && stop.canRetry))
    && state !== 'finished' && state !== 'failed' && state !== 'unknown' && state !== 'stopping'
}

type StopFocus = { trigger: HTMLButtonElement | null; row: HTMLHeadingElement | null }

function SessionRow({ session, onSelect }: {
  session: AiSession
  onSelect?: (sessionId: string, focus: StopFocus) => void
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const descriptionId = useId()
  const stop = session.stop
  return <li className="space-y-2 py-3 first:pt-0 last:pb-0">
    <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
      <div className="min-w-0 flex-1 basis-36">
        <h3 ref={heading} tabIndex={-1} className="wrap-anywhere text-sm font-medium">{session.agentName}</h3>
        <p className="wrap-anywhere text-sm text-muted-foreground">{session.projectName}</p>
        <p className="wrap-anywhere font-mono text-xs text-muted-foreground">{session.id}</p>
      </div>
      <div role="status" className="max-w-full"><StateBadge ready={session.state === 'running'}>{sessionLabels[session.state]}</StateBadge></div>
    </div>
    {stop.state === 'pending' && <PanelMessage>Oczekiwanie na potwierdzenie zatrzymania.</PanelMessage>}
    {stop.state === 'error' && <PanelMessage error>{stop.message ?? 'Nie udało się potwierdzić zatrzymania sesji.'}</PanelMessage>}
    {stop.state === 'unavailable' && stop.message && <PanelMessage>{stop.message}</PanelMessage>}
    {onSelect && canStop(session) && <>
      <Button type="button" size="sm" variant="outline" aria-haspopup="dialog" aria-describedby={descriptionId}
        onClick={event => onSelect(session.id, { trigger: event.currentTarget, row: heading.current })}>
        <Square aria-hidden="true" />Zatrzymaj sesję
      </Button>
      <span id={descriptionId} className="sr-only">{session.agentName} · {session.projectName} · {session.id}</span>
    </>}
  </li>
}

export function AgentSessions({ sessions, onRequestStop }: AgentSessionsProps) {
  const titleId = useId()
  const title = useRef<HTMLHeadingElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef<StopFocus>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const target = onRequestStop && sessions.state === 'ready'
    ? sessions.value.find(session => session.id === selectedId && canStop(session))
    : undefined

  useLayoutEffect(() => {
    if (selectedId !== null && !target) setSelectedId(null)
  }, [selectedId, target])

  function select(sessionId: string, focus: StopFocus) {
    returnFocus.current = focus
    setSelectedId(sessionId)
  }

  function confirm() {
    if (!target || !onRequestStop) return
    if (returnFocus.current) returnFocus.current.trigger = null
    setSelectedId(null)
    onRequestStop(target.id)
  }

  return <section aria-labelledby={titleId} className="min-w-0">
    <Card>
      <CardHeader><CardTitle ref={title} id={titleId} aria-level={2} tabIndex={-1}>Sesje agentów</CardTitle></CardHeader>
      <CardContent>
        {sessions.state !== 'ready' ? <ReadNotice read={sessions} /> : sessions.value.length === 0
          ? <PanelMessage>Brak sesji agentów.</PanelMessage>
          : <ul className="divide-y">
            {sessions.value.map(session => <SessionRow key={session.id} session={session} onSelect={onRequestStop && select} />)}
          </ul>}
      </CardContent>
    </Card>
    <AlertDialog.Root open={!!target} onOpenChange={open => { if (!open) setSelectedId(null) }}>
      <AlertDialog.Portal>
        <AlertDialog.Backdrop className="fixed inset-0 z-50 bg-black/50" />
        <AlertDialog.Popup initialFocus={cancel} finalFocus={() => {
          const focus = returnFocus.current
          // Refreshes can remove the opener, or the entire row, while the dialog is open.
          if (focus?.trigger?.isConnected) return focus.trigger
          if (focus?.row?.isConnected) return focus.row
          return title.current
        }} className="fixed inset-0 z-50 m-auto h-fit max-h-[90dvh] w-[min(94vw,28rem)] space-y-3 overflow-y-auto rounded-xl border bg-background p-4 text-foreground shadow-xl">
          <AlertDialog.Title className="text-lg font-semibold">Zatrzymać tę sesję?</AlertDialog.Title>
          <AlertDialog.Description render={<div />} className="space-y-1">
            <p className="wrap-anywhere text-sm">{target?.agentName} · {target?.projectName}</p>
            <p className="wrap-anywhere font-mono text-xs text-muted-foreground">{target?.id}</p>
          </AlertDialog.Description>
          <div className="flex flex-wrap gap-2">
            <AlertDialog.Close render={<Button ref={cancel} type="button" variant="outline" />}>Anuluj</AlertDialog.Close>
            <Button type="button" variant="destructive" className="dark:text-background" onClick={confirm}>
              Potwierdź zatrzymanie
            </Button>
          </div>
        </AlertDialog.Popup>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  </section>
}
