import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Button } from '@/components/ui/button'
import { ExternalLink } from 'lucide-react'
import { PageHeader } from './page-header'
import { PaperclipOrganizations } from './paperclip-organizations'
import { PaperclipAgentSetup } from './paperclip-agent-setup'
import { AgentSessions, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge, type UnavailableRead } from './ai-panel/panel-state'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { NativeSelect, NativeSelectOption } from './ui/native-select'
import { companyDirectory, type PaperclipCompany, type PaperclipDirectory, paperclipSessionAccess, paperclipAdmission, paperclipExecutionState, paperclipPanelUrl, confirmsAdmission, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  type AdmissionChange, type PaperclipSnapshot, type RunTarget } from '@/lib/paperclip-panel'

const admissionLabels = { open: 'Brak lokalnej blokady', draining: 'Wstrzymane, zatrzymanie niepotwierdzone',
  off: 'Wstrzymane, zatrzymanie potwierdzone' }
const executionLabels = { running: 'Wykonanie potwierdzone', idle: 'Brak aktywnych sesji', unknown: 'Niepotwierdzone' }
const readTimeoutMs = 10000
const snapshotMaxAgeMs = 5000
type Observation = UnavailableRead | { state: 'ready'; value: PaperclipSnapshot; expiresAt: number }

function ModelConnections() {
  const [companies, setCompanies] = useState<PaperclipCompany[] | string>()
  const [selected, setSelected] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    void request<PaperclipDirectory>('GET', '/api/paperclip/admin/projects', undefined, undefined,
      AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]))
      .then(reply => { if (!controller.signal.aborted) setCompanies(companyDirectory(reply)) })
      .catch(() => { if (!controller.signal.aborted) setCompanies('Nie potwierdzono listy organizacji Paperclip.') })
    return () => controller.abort()
  }, [])
  const company = Array.isArray(companies) && companies.find(row => row.id === selected)
  const apps = company && paperclipPanelUrl + encodeURIComponent(company.prefix) + '/apps/'
  return <div className="max-w-prose space-y-2 pb-2 text-muted-foreground">
    <p>Połączenia z dostawcami dodajesz w Paperclip. Jeśli kreator CEO nie obsługuje logowania,
      opuść go i zachowaj szkic agenta.</p>
    {Array.isArray(companies) ? <label className="grid min-w-0 gap-1">
      Organizacja Paperclip
      <NativeSelect className="text-foreground" value={selected} onChange={event => setSelected(event.target.value)}>
        <NativeSelectOption value="">Wybierz organizację</NativeSelectOption>
        {companies.map(row => <NativeSelectOption key={row.id} value={row.id}>{row.name} · {row.prefix}</NativeSelectOption>)}
      </NativeSelect>
    </label> : <p role="status">{companies ?? 'Pobieranie organizacji…'}</p>}
    {apps && <div className="flex flex-wrap gap-x-4 text-foreground">
      <a className="inline-flex min-h-11 items-center gap-2 underline" href={apps + 'category/ai'}
        target="_blank" rel="noopener noreferrer">
        <ExternalLink className="size-4 shrink-0" />Dostawcy modeli w Paperclip
      </a>
      <a className="inline-flex min-h-11 items-center gap-2 underline" href={apps + 'connect?source=openai&identity=user'}
        target="_blank" rel="noopener noreferrer">
        <ExternalLink className="size-4 shrink-0" />Połącz osobistą subskrypcję OpenAI
      </a>
    </div>}
    <p>Sprawdź organizację w otwartej karcie. Nie każdy dostawca z katalogu obsługuje pracę w DevStack Native.</p>
    <p>Przy subskrypcji OpenAI opcja <strong>Just me</strong> dotyczy użytkownika.
      Domyślnie połączenia mogą używać wszyscy agenci tej organizacji.
      Aby to ograniczyć, przed logowaniem wybierz <strong>Change → Just agents I pick</strong>.</p>
    <p>Wybierz <strong>Subscription</strong>, zaloguj się i kliknij <strong>Connect</strong>.
      Jeśli pojawi się wybór środowiska logowania, użyj <strong>Local</strong>.</p>
    <p>Połączenie konta nie uruchamia agenta. Do pracy z Codexem wybierz <strong>DevStack Native</strong>.
      Jeśli test środowiska nie powiedzie się, zachowaj szkic. Nie przełączaj wykonawcy na Local.</p>
  </div>
}

export function LocalAiView({ csrf }: { csrf: string }) {
  const title = useId()
  const [showHelp, setShowHelp] = useState(false)
  const [observation, setObservation] = useState<Observation>({ state: 'loading' })
  const [changing, setChanging] = useState(false)
  const [stopping, setStopping] = useState<RunTarget[]>([])
  const pending = changing || stopping.length > 0
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState<string>()
  const [admissionSelection, setAdmissionSelection] = useState<AdmissionChange | null>(null)
  const cancelAdmission = useRef<HTMLButtonElement>(null)
  const mutation = useRef(false)
  const readGeneration = useRef(0)

  useEffect(() => {
    if (changing) return
    const generation = readGeneration.current
    let cancelled = false
    let controller: AbortController | undefined
    let pollTimer: ReturnType<typeof setTimeout>
    async function poll() {
      if (document.hidden || cancelled || generation !== readGeneration.current) return
      const read = new AbortController()
      controller = read
      const stale = () => cancelled || controller !== read || generation !== readGeneration.current
      const deadline = setTimeout(() => read.abort(), readTimeoutMs)
      try {
        const reply = await request<unknown>('GET', paperclipRoutes.state, undefined, undefined, read.signal)
        if (!stale() && !read.signal.aborted) setObservation(isPaperclipSnapshot(reply)
          ? { state: 'ready', value: reply, expiresAt: performance.now() + snapshotMaxAgeMs } : { state: 'unknown' })
      } catch {
        if (!stale()) setObservation({ state: 'unknown' })
      } finally {
        clearTimeout(deadline)
        if (!stale()) pollTimer = setTimeout(poll, 1500)
      }
    }
    function suspend() {
      clearTimeout(pollTimer)
      controller?.abort()
      controller = undefined
    }
    function visibilityChanged() {
      suspend()
      if (document.hidden) {
        setObservation({ state: 'loading' })
      } else {
        void poll()
      }
    }
    document.addEventListener('visibilitychange', visibilityChanged)
    void poll()
    return () => {
      cancelled = true
      document.removeEventListener('visibilitychange', visibilityChanged)
      suspend()
    }
  }, [changing, refresh])

  useEffect(() => {
    if (observation.state !== 'ready') return
    const timer = setTimeout(() => setObservation(current => current === observation ? { state: 'unknown' } : current),
      Math.max(0, observation.expiresAt - performance.now()))
    return () => clearTimeout(timer)
  }, [observation])

  async function operate(action: () => Promise<unknown>, failure: string) {
    if (mutation.current || stopping.length) return
    mutation.current = true
    ++readGeneration.current
    setChanging(true)
    setError(undefined)
    try {
      if (await action() === undefined) setError(failure)
    } finally {
      // Refresh capabilities and receipts before accepting another command.
      setObservation({ state: 'loading' })
      mutation.current = false
      setChanging(false)
      setRefresh(value => value + 1)
    }
  }

  function freshSnapshot() {
    return observation.state === 'ready' && performance.now() < observation.expiresAt ? observation.value : undefined
  }
  const state: PanelRead<PaperclipSnapshot> = observation.state === 'ready' && !freshSnapshot()
    ? { state: 'unknown' } : observation

  async function stopRun(target: RunTarget) {
    if (mutation.current || stopping.some(run => samePaperclipRun(run, target))) return
    const snapshot = freshSnapshot()
    if (snapshot?.active.state !== 'confirmed' || !snapshot.active.runs.some(run =>
      samePaperclipRun(run, target) && run.can_stop && run.state !== 'stopping')) return
    const failure = `Nie potwierdzono zatrzymania uruchomienia ${target.run_id}.`
    // A native receipt can arrive after the next poll. Keep Stop available
    // for other runs while continuing to require a fresh exact target.
    setStopping(current => [...current, target])
    setError(undefined)
    const result = await runOperation(paperclipRoutes.stop, csrf, target, {
      title: 'Zatrzymywanie uruchomienia',
      onResult: reply => {
        const outcome = confirmedStopOutcome(reply, target)
        if (!outcome) throw new Error(failure)
        const title = `${outcome.label} · ${target.run_id}`
        return outcome.stopped ? title : { kind: 'info', title }
      },
      formatError: () => new Error(failure),
    })
    if (result === undefined) setError(failure)
    setStopping(current => current.filter(run => !samePaperclipRun(run, target)))
    ++readGeneration.current
    setObservation({ state: 'loading' })
    setRefresh(value => value + 1)
  }

  const execution = paperclipExecutionState(state.state === 'ready' ? state.value : undefined)
  const admission = paperclipAdmission(freshSnapshot())
  const integration = state.state === 'ready' ? state.value.integration : undefined
  const idleOpen = execution === 'idle' && admission?.mode === 'open' && integration?.state === 'unknown' &&
    integration.reason !== 'disabled'
  const recentChannel = idleOpen && integration.channel === 'recent'
  const admissionChange = admission?.change
  const currentSelection = admissionSelection && admissionChange?.action === admissionSelection.action &&
    admissionChange.previous_revision === admissionSelection.previous_revision ? admissionSelection : null
  useLayoutEffect(() => {
    if (admissionSelection && !currentSelection) setAdmissionSelection(null)
  }, [admissionSelection, currentSelection])
  const enabling = currentSelection?.action === 'enable'

  function changeAdmission() {
    if (!currentSelection) return
    const change = currentSelection
    setAdmissionSelection(null)
    const failure = change.action === 'enable' ? 'Nie potwierdzono zdjęcia lokalnej blokady DevStack.' :
      'Nie potwierdzono zatrzymania sesji Paperclip w DevStack. Odśwież stan lokalnej blokady.'
    const title = change.action === 'enable' ? 'Zdejmowanie lokalnej blokady DevStack' : 'Zatrzymywanie sesji Paperclip w DevStack'
    void operate(() => runOperation(paperclipRoutes.maintenance, csrf, change, {
      title,
      onResult: reply => {
        if (!confirmsAdmission(reply, change)) throw new Error(failure)
        return change.action === 'enable' ? 'Zdjęto lokalną blokadę DevStack. Nie zmieniono kolejki Paperclip.' : 'Potwierdzono zatrzymanie sesji Paperclip w DevStack'
      },
      formatError: () => new Error(failure),
    }), failure)
  }

  const sessions: PanelList<AiSession> = state.state !== 'ready' ? state : state.value.active.state === 'unknown' ?
    { state: 'unknown' } : { state: 'ready', value: state.value.active.runs.map(run => ({
      id: run.session_id,
      run: { project_id: run.project_id, session_id: run.session_id, run_id: run.run_id },
      agentName: run.project_id === null ? 'Paperclip Chat' : 'Paperclip',
      profileName: paperclipSessionAccess(run.profile),
      executorName: run.executor === 'native_runner' ? 'Paperclip Runner' : 'Niepotwierdzony',
      projectName: run.project_id === null ? 'Bez dostępu do projektów' :
        state.value.projects.find(project => project.project_id === run.project_id)?.name ?? 'Projekt niepotwierdzony',
      state: run.state,
      stop: { state: run.state === 'stopping' || stopping.some(target => samePaperclipRun(run, target))
        ? 'pending' : run.can_stop && !changing ? 'available' : 'unavailable' },
    })) }

  const channels = integration?.channels
  const capacity = channels === 1 || channels === 2 ? channels : undefined
  const count = sessions.state === 'ready' ? sessions.value.length : undefined
  return <div role="region" aria-label="Integracja Paperclip" className="min-w-0 space-y-3">
    <PageHeader title="Paperclip" actions={<a className="inline-flex min-h-10 items-center gap-2 rounded-md border bg-card px-3 text-sm font-medium hover:bg-secondary"
      href={paperclipPanelUrl} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-4" />Otwórz Paperclip</a>} />
    <PaperclipOrganizations csrf={csrf} />
    <PaperclipAgentSetup csrf={csrf} />
    <details className="text-sm" onToggle={event => setShowHelp(event.currentTarget.open)}>
      <summary className="min-h-10 cursor-pointer py-2 font-medium">Połączenia z modelami w Paperclip</summary>
      {showHelp && <ModelConnections />}
    </details>
    <div className="grid gap-3 sm:grid-cols-2">
      <Card><CardContent className="space-y-2" role="status" aria-label="Połączenie wykonawcze Paperclip">
        <p className="text-sm font-medium">Połączenie wykonawcze</p>
        <StateBadge ready={execution === 'running' || recentChannel}>
          {execution === 'running' ? 'Potwierdzone dla aktywnej sesji' : recentChannel ? 'Kanał ostatnio potwierdzony' :
            integration?.state === 'blocked' ? 'Zablokowane' : 'Brak potwierdzenia połączenia'}
        </StateBadge>
      </CardContent></Card>
      <Card><CardContent className="space-y-2" role="status" aria-label="Stan wykonania Paperclip">
        <p className="text-sm font-medium">Aktywne wykonania / kanały</p>
        <p className="flex flex-wrap items-center gap-2"><strong>{count ?? '—'} / {capacity ?? '—'}</strong>
          <span className="text-xs text-muted-foreground">{executionLabels[execution]}</span>
          {!capacity && <span className="text-xs text-muted-foreground">Liczba kanałów niepotwierdzona</span>}
        </p>
      </CardContent></Card>
    </div>
    <section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={title} aria-level={2}>Dostęp lokalny</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {state.state === 'ready' ? <>
          <div role="status" aria-label="Blokada lokalna (DevStack)" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Blokada lokalna (DevStack)</span><StateBadge ready={admission?.mode === 'off'}>
              {admission ? admissionLabels[admission.mode] : 'Stan blokady niedostępny'}
            </StateBadge>
          </div>
        </> : state.state === 'loading' ? <ReadNotice read={state} /> :
          <PanelMessage>Stan połączenia i blokady niedostępny.</PanelMessage>}
        <p className="text-sm text-muted-foreground">
          Ta blokada dotyczy tylko uruchomień w DevStack. Paperclip może nadal osobno wstrzymywać swoją kolejkę.
        </p>
        {admissionChange && <Button type="button" variant="outline" size="sm" disabled={pending}
          className="h-auto min-h-8 max-w-full whitespace-normal py-1" onClick={() => setAdmissionSelection(admissionChange)}>
          {admissionChange.action === 'enable' ? 'Zdejmij lokalną blokadę' : admission?.mode === 'draining' ?
            'Ponów zatrzymanie sesji w DevStack' : 'Zablokuj i zatrzymaj sesje'}
        </Button>}
        <AlertDialog.Root open={!!currentSelection} onOpenChange={open => { if (!open) setAdmissionSelection(null) }}>
          <AlertDialog.Portal>
            <AlertDialog.Backdrop className="fixed inset-0 z-50 bg-black/50" />
            <AlertDialog.Popup initialFocus={cancelAdmission}
              className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-3 rounded-xl border bg-card p-4 shadow-xl">
              <AlertDialog.Title className="font-semibold">
                {enabling ? 'Zdjąć lokalną blokadę DevStack?' : 'Włączyć lokalną blokadę DevStack?'}
              </AlertDialog.Title>
              <AlertDialog.Description className="text-sm text-muted-foreground">
                {enabling ? 'Ta zmiana nie wznawia kolejki Paperclip. Zadania projektowe wymagają ważnego przydziału. Chat zespołu nie otrzymuje dostępu do plików projektu.' :
                  'DevStack zablokuje nowe uruchomienia integracji i zweryfikuje zakończenie bieżących sesji. Nie zmieni to kolejki Paperclip.'}
              </AlertDialog.Description>
              <div className="flex flex-wrap justify-end gap-2">
                <AlertDialog.Close render={<Button ref={cancelAdmission} type="button" variant="outline" />}>Anuluj</AlertDialog.Close>
                <Button type="button" variant={enabling ? 'default' : 'destructive'} disabled={pending}
                  onClick={changeAdmission}>{enabling ? 'Potwierdź zdjęcie lokalnej blokady' : 'Potwierdź zatrzymanie'}</Button>
              </div>
            </AlertDialog.Popup>
          </AlertDialog.Portal>
        </AlertDialog.Root>
        {error && <PanelMessage error>{error}</PanelMessage>}
      </CardContent>
    </Card>
    </section>
    <AgentSessions sessions={sessions} onRequestStop={session => { if (session.run) void stopRun(session.run) }} />
  </div>
}
