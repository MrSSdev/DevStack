import { useId, useRef } from 'react'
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

function StopButton({ session, onRequest }: { session: AiSession; onRequest: (sessionId: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const headingId = useId()
  const descriptionId = useId()
  const targetId = useId()
  return <>
    <Button type="button" size="sm" variant="outline" aria-haspopup="dialog" aria-describedby={descriptionId}
      onClick={() => dialog.current?.showModal()}>
      <Square aria-hidden="true" />Zatrzymaj sesję
    </Button>
    <span id={descriptionId} className="sr-only">{session.agentName} · {session.projectName} · {session.id}</span>
    <dialog ref={dialog} aria-labelledby={headingId} aria-describedby={targetId} className="fixed inset-0 m-auto max-h-[90dvh] w-[min(94vw,28rem)] overflow-y-auto rounded-xl border bg-background p-4 text-foreground shadow-xl backdrop:bg-black/50">
      <div className="space-y-3">
        <h3 id={headingId} className="text-lg font-semibold">Zatrzymać tę sesję?</h3>
        <div id={targetId} className="space-y-1">
          <p className="wrap-anywhere text-sm">{session.agentName} · {session.projectName}</p>
          <p className="wrap-anywhere font-mono text-xs text-muted-foreground">{session.id}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" autoFocus onClick={() => dialog.current?.close()}>Anuluj</Button>
          <Button type="button" variant="destructive" className="dark:text-background" onClick={() => {
            dialog.current?.close()
            onRequest(session.id)
          }}>Potwierdź zatrzymanie</Button>
        </div>
      </div>
    </dialog>
  </>
}

function SessionRow({ session, onRequest }: { session: AiSession; onRequest?: (sessionId: string) => void }) {
  const heading = useRef<HTMLHeadingElement>(null)
  const stop = session.stop
  const canRequest = (stop.state === 'available' || (stop.state === 'error' && stop.canRetry))
    && session.state !== 'finished' && session.state !== 'failed' && session.state !== 'unknown' && session.state !== 'stopping'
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
    {onRequest && canRequest && <StopButton session={session} onRequest={sessionId => {
      heading.current?.focus()
      onRequest(sessionId)
    }} />}
  </li>
}

export function AgentSessions({ sessions, onRequestStop }: AgentSessionsProps) {
  const titleId = useId()
  return <section aria-labelledby={titleId} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={titleId} aria-level={2}>Sesje agentów</CardTitle></CardHeader>
      <CardContent>
        {sessions.state !== 'ready' ? <ReadNotice read={sessions} /> : sessions.value.length === 0
          ? <PanelMessage>Brak sesji agentów.</PanelMessage>
          : <ul className="divide-y">
            {sessions.value.map(session => <SessionRow key={session.id} session={session} onRequest={onRequestStop} />)}
          </ul>}
      </CardContent>
    </Card>
  </section>
}
