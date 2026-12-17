import { type ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Square } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { PanelMessage, ReadNotice, StateBadge, type PanelList } from './panel-state'
import { paperclipSessionAccess, isPaperclipHistory, paperclipRoutes, settlementLabels, type PaperclipHistory, type RunTarget } from '@/lib/paperclip-panel'
import type { Scope } from '@/lib/paperclip-admin'
import type { PaperclipProject } from '@/lib/paperclip-panel'
import { NativeSelect } from '@/components/ui/native-select'
import { request } from '@/lib/api'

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
  run?: RunTarget
  started?: string
  agentName: string
  projectName: string
  profileName?: string
  executorName?: string
  state: SessionState
  stop: StopState
}

type HistoryProps = { scope?: Scope; projects?: PaperclipProject[] }

export type AgentSessionsProps = {
  sessions: PanelList<AiSession>
  children?: ReactNode
  capacity?: number
  onRequestStop?: (session: AiSession) => void
}

const sessionKey = ({ id, run }: AiSession) => run ? `${run.project_id}/${run.session_id}/${run.run_id}` : id

function canStop({ state, stop }: AiSession) {
  return (stop.state === 'available' || (stop.state === 'error' && stop.canRetry))
    && state !== 'finished' && state !== 'failed' && state !== 'unknown' && state !== 'stopping'
}

type StopFocus = { trigger: HTMLButtonElement | null; row: HTMLHeadingElement | null }

function SessionRow({ session, onSelect }: {
  session: AiSession
  onSelect?: (session: AiSession, focus: StopFocus) => void
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const descriptionId = useId()
  const stop = session.stop
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!session.started) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [session.started])
  const duration = session.started && Math.floor((now - Date.parse(session.started)) / 1000)
  return <li className="space-y-2 py-3 first:pt-0 last:pb-0">
    <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
      <div className="min-w-0 flex-1 basis-36">
        <h3 ref={heading} tabIndex={-1} className="wrap-anywhere text-sm font-medium">{session.agentName}</h3>
        <p className="wrap-anywhere text-sm text-muted-foreground">{session.projectName}</p>
        {session.profileName && <p className="wrap-anywhere text-sm">Profil sesji: {session.profileName}</p>}
        {session.executorName && <p className="wrap-anywhere text-sm">Wykonawca: {session.executorName}</p>}
        {typeof duration === 'number' && duration >= 0 && <p className="text-xs text-muted-foreground">Czas pracy · {Math.floor(duration / 60)} min {duration % 60} s</p>}
        <details><summary className="cursor-pointer py-1 text-xs">Identyfikatory</summary>
        <p className="wrap-anywhere font-mono text-xs text-muted-foreground">{session.id}</p>
        {session.run && <p className="wrap-anywhere font-mono text-xs text-muted-foreground">
          {session.run.run_id}</p>}</details>
      </div>
      <div role="status" className="max-w-full"><StateBadge ready={session.state === 'running'}>{sessionLabels[session.state]}</StateBadge></div>
    </div>
    {stop.state === 'pending' && <PanelMessage>Oczekiwanie na potwierdzenie zatrzymania.</PanelMessage>}
    {stop.state === 'error' && <PanelMessage error>{stop.message ?? 'Nie udało się potwierdzić zatrzymania sesji.'}</PanelMessage>}
    {stop.state === 'unavailable' && stop.message && <PanelMessage>{stop.message}</PanelMessage>}
    {onSelect && canStop(session) && <>
      <Button type="button" size="sm" variant="outline" aria-haspopup="dialog" aria-describedby={descriptionId}
        onClick={event => onSelect(session, { trigger: event.currentTarget, row: heading.current })}>
        <Square aria-hidden="true" />Zatrzymaj sesję
      </Button>
      <span id={descriptionId} className="sr-only">
        {session.agentName} · {session.projectName} · {session.id}{session.run && ` · ${session.run.run_id}`}
      </span>
    </>}
  </li>
}

function SessionHistory({ scope, projects = [] }: HistoryProps) {
  const [project, setProject] = useState('')
  const [agent, setAgent] = useState('')
  const [status, setStatus] = useState('')
  const [current, setCurrent] = useState(false)
  const lookup = (id: string) => scope?.runs.find(r => r.id === id)?.agent
  useEffect(() => { setAgent(''); setCurrent(false) }, [scope?.company])
  const [history, setHistory] = useState<PaperclipHistory | 'loading' | 'unknown'>('loading')
  const [revision, setRevision] = useState(0)
  useLayoutEffect(() => {
    const controller = new AbortController()
    let retry: ReturnType<typeof setTimeout> | undefined
    const deadline = setTimeout(() => {
      clearTimeout(retry)
      controller.abort()
      setHistory('unknown')
    }, 10000)
    async function read(canRetry: boolean) {
      try {
        const reply = await request<unknown>('GET', paperclipRoutes.history, undefined, undefined, controller.signal)
        if (!controller.signal.aborted) setHistory(isPaperclipHistory(reply) ? reply : 'unknown')
      } catch (error) {
        if (controller.signal.aborted) return
        // A session transition can briefly hold the registry lock. Both reads share one deadline.
        if (canRetry && error instanceof Error && 'status' in error && error.status === 503) {
          retry = setTimeout(() => void read(false), 500)
          return
        }
        setHistory('unknown')
      }
      clearTimeout(deadline)
    }
    setHistory('loading')
    void read(true)
    return () => {
      clearTimeout(retry)
      clearTimeout(deadline)
      controller.abort()
    }
  }, [revision])

  const rows = typeof history === 'string' ? [] : history.sessions.filter(r =>
    (!status || r.outcome === status) && (!project || (r.project_id ?? 'chat') === project) &&
    (!current || lookup(r.run_id)) && (!agent || lookup(r.run_id) === agent))
  return <div className="space-y-2">
    <p className="text-sm text-muted-foreground">Ostatnie 20 zapisów DevStack i sesje wymagające odzyskania.
      Wynik zadania sprawdzisz w Paperclip po identyfikatorze uruchomienia.</p>
    <Button type="button" size="sm" variant="outline" disabled={history === 'loading'}
      onClick={() => setRevision(n => n + 1)}>Odśwież historię</Button>
    {history === 'loading' ? <PanelMessage>Odczytywanie historii…</PanelMessage> :
      history === 'unknown' ? <PanelMessage error>Nie można potwierdzić historii sesji.</PanelMessage> :
      history.sessions.length === 0 ? <PanelMessage>Brak zakończonych sesji.</PanelMessage> :
      <>
      <div className="grid gap-2 sm:grid-cols-2">
        <NativeSelect aria-label="Projekt w historii" value={project} onChange={e => setProject(e.target.value)}>
          <option value="">Wszystkie projekty</option><option value="chat">Chat bez projektu</option>
          {projects.map(p => <option key={p.project_id} value={p.project_id}>{p.name}</option>)}
        </NativeSelect>
        <NativeSelect aria-label="Status w historii" value={status} onChange={e => setStatus(e.target.value)}>
          <option value="">Wszystkie stany</option>
          {Object.entries(settlementLabels).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
        </NativeSelect>
        {scope && <>
          <NativeSelect aria-label="Agent w historii" value={agent} onChange={e => setAgent(e.target.value)}>
            <option value="">Wszyscy agenci</option>
            {scope.agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
          </NativeSelect>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={current}
            onChange={e => setCurrent(e.target.checked)} />Tylko aktywna organizacja</label>
          <p className="text-xs text-muted-foreground sm:col-span-2">Filtry organizacji i agenta obejmują sesje dopasowane do ostatnich 100 wykonań wybranej organizacji.</p>
        </>}
      </div>
      {!rows.length && <PanelMessage>Brak wyników.</PanelMessage>}
      <ul className="divide-y">{rows.map(row => <li key={row.run_id} className="wrap-anywhere py-3 text-sm">
        <p className="font-medium">{settlementLabels[row.outcome]} · {paperclipSessionAccess(row.profile)}</p>
        <p>{row.outcome === 'recovery_required' ? 'Sprzątanie niepotwierdzone' :
          'Sprzątanie potwierdzone · ' + new Date(row.recorded_at).toLocaleString('pl-PL')}</p>
        {row.project_id === null ? <p>Paperclip Chat · bez dostępu do projektów</p> :
          <p>{projects.find(p => p.project_id === row.project_id)?.name ?? 'Sesja projektowa'}</p>}
        <p>{scope?.agents.find(a => a.id === lookup(row.run_id))?.name}</p>
        <details><summary className="cursor-pointer py-1 text-xs">Identyfikatory</summary>
        <p>Sesja <code>{row.session_id}</code></p>
        <p>Uruchomienie <code>{row.run_id}</code></p>
        </details>
      </li>)}</ul></>}
  </div>
}

export function HistoryCard({ scope, projects }: HistoryProps) {
  return <section aria-label="Historia" className="min-w-0"><Card>
    <CardHeader><CardTitle aria-level={2}>Historia</CardTitle></CardHeader>
    <CardContent><SessionHistory scope={scope} projects={projects} /></CardContent>
  </Card></section>
}

export function AgentSessions({ sessions, onRequestStop, children, capacity }: AgentSessionsProps) {
  const titleId = useId()
  const title = useRef<HTMLHeadingElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef<StopFocus>(null)
  const [selected, setSelected] = useState<AiSession | null>(null)
  const target = selected && onRequestStop && sessions.state === 'ready' &&
    sessions.value.some(session => sessionKey(session) === sessionKey(selected) && canStop(session)) ? selected : null

  useLayoutEffect(() => {
    if (selected && !target) setSelected(null)
  }, [selected, target, sessions.state])

  function select(session: AiSession, focus: StopFocus) {
    returnFocus.current = focus
    setSelected({ ...session, run: session.run && { ...session.run } })
  }

  function confirm() {
    if (!target || !onRequestStop) return
    // The exact-run refresh can remove the entire row, including its heading.
    if (target.run) returnFocus.current = null
    else if (returnFocus.current) returnFocus.current.trigger = null
    setSelected(null)
    onRequestStop(target)
  }

  return <section aria-labelledby={titleId} className="min-w-0">
    <Card>
      <CardHeader><CardTitle ref={title} id={titleId} aria-level={2} tabIndex={-1}>Aktywne wykonania</CardTitle></CardHeader>
      <CardContent>
        <p className="mb-2 text-xs text-muted-foreground">Kanały · {sessions.state === 'ready' ? sessions.value.length : '—'} / {capacity ?? '—'}</p>
        {sessions.state !== 'ready' ? <ReadNotice read={sessions} /> : sessions.value.length === 0
          ? <PanelMessage>Brak aktywnych sesji.</PanelMessage>
          : <ul className="divide-y">
            {sessions.value.map(session => <SessionRow key={sessionKey(session)} session={session} onSelect={onRequestStop && select} />)}
          </ul>}
        {children}
      </CardContent>
    </Card>
    <AlertDialog.Root open={!!target} onOpenChange={open => { if (!open) setSelected(null) }}>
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
            <p className="wrap-anywhere font-mono text-xs text-muted-foreground">
              {target?.run && <span className="sr-only">Sesja </span>}<span>{target?.id}</span>
            </p>
            {target?.run && <p className="wrap-anywhere font-mono text-xs text-muted-foreground">
              <span className="sr-only">Uruchomienie </span><span>{target.run.run_id}</span>
            </p>}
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
