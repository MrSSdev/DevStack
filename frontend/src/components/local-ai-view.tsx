import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Button } from '@/components/ui/button'
import { ExtensionHeader } from './extension-header'
import { HistoryCard } from './ai-panel/agent-sessions'
import { IntegrationStatus, IntegrationSettings, OrganizationSelector, PaperclipOrganizations } from './paperclip-organizations'
import { Connections } from './paperclip-connections'
import { Agents } from './paperclip-agents'
import { usePaperclipAdmin, message, outcomes } from '@/lib/paperclip-admin'
import { AgentSessions, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge, type UnavailableRead } from './ai-panel/panel-state'
import { request, runOperation } from '@/lib/api'
import { paperclipSessionAccess, paperclipAdmission, paperclipExecutionState, confirmsAdmission, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  type AdmissionChange, type PaperclipSnapshot, type RunTarget } from '@/lib/paperclip-panel'

const sections = [
  { id: 'overview', label: 'Przegląd' }, { id: 'companies', label: 'Organizacje' },
  { id: 'connections', label: 'Połączenia AI' }, { id: 'agents', label: 'Agenci' },
  { id: 'history', label: 'Historia' }, { id: 'settings', label: 'Ustawienia' },
] as const
type SectionId = typeof sections[number]['id']

const admissionLabels = { open: 'Brak lokalnej blokady', draining: 'Wstrzymane, zatrzymanie niepotwierdzone',
  off: 'Wstrzymane, zatrzymanie potwierdzone' }
const executionLabels = { running: 'Wykonanie potwierdzone', idle: 'Brak aktywnych sesji', unknown: 'Niepotwierdzone' }
const readTimeoutMs = 10000
const snapshotMaxAgeMs = 5000
type Observation = UnavailableRead | { state: 'ready'; value: PaperclipSnapshot; expiresAt: number }

export function LocalAiView({ csrf, launcher, clearLauncher }: { csrf: string; launcher?: string; clearLauncher: () => void }) {
  const [section, setSection] = useState<SectionId>(launcher ? 'agents' : 'overview')
  const admin = usePaperclipAdmin(csrf)
  const [localName, rememberName] = useState<string>()
  const { company, scope } = admin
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
  const nativeRunning = execution === 'running' && state.state === 'ready' && state.value.active.state === 'confirmed' &&
    state.value.active.runs.some(run => run.state === 'running' && run.executor === 'native_runner')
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
      agentName: scope?.agents.find(a => a.id === scope.runs.find(r => r.id === run.run_id)?.agent)?.name ??
        (run.project_id === null ? 'Paperclip Chat' : 'Paperclip'),
      started: scope?.runs.find(r => r.id === run.run_id)?.started,
      profileName: paperclipSessionAccess(run.profile),
      executorName: run.executor === 'native_runner' ? 'Paperclip Runner' : 'Niepotwierdzony',
      projectName: run.project_id === null ? 'Bez dostępu do projektów' :
        state.value.projects.find(project => project.project_id === run.project_id)?.name ?? 'Projekt niepotwierdzony',
      state: run.state,
      stop: { state: run.state === 'stopping' || stopping.some(target => samePaperclipRun(run, target))
        ? 'pending' : run.can_stop && !changing ? 'available' : 'unavailable' },
    })) }

  // Local polling remains authoritative for Stop. Refresh the optional
  // Board labels once when a new set of active runs is observed.
  const activeIds = sessions.state === 'ready' ? sessions.value.map(s => s.run?.run_id).sort().join(',') : undefined
  const lastActiveIds = useRef<string>(undefined)
  useEffect(() => {
    if (activeIds === undefined) return
    if (lastActiveIds.current !== undefined && lastActiveIds.current !== activeIds && scope) admin.refreshScope()
    lastActiveIds.current = activeIds
  }, [activeIds, scope, admin.refreshScope])

  const channels = integration?.channels
  const capacity = channels === 1 || channels === 2 ? channels : undefined
  const count = sessions.state === 'ready' ? sessions.value.length : undefined
  return <div role="region" aria-label="Integracja Paperclip" className="min-w-0 space-y-3">
    <ExtensionHeader<SectionId> title="Paperclip" sections={sections} selected={section} onSelect={next => { clearLauncher(); setSection(next) }} />
    {section !== 'overview' && count !== undefined && count > 0 &&
      <Button variant="outline" size="sm" className="h-auto min-h-10 max-w-full whitespace-normal"
        onClick={() => setSection('overview')}>Aktywne wykonania · {count} · Przejdź do Stop</Button>}
    {section !== 'overview' && <OrganizationSelector admin={admin} />}
    {section !== 'overview' && admin.error && <PanelMessage error>{message(admin.error)}</PanelMessage>}
    {admin.notice && <PanelMessage error={!outcomes.includes(admin.notice)}>{message(admin.notice)}</PanelMessage>}
    {section === 'companies' && <PaperclipOrganizations admin={admin} showAgents={() => setSection('agents')} />}
    {(section === 'connections' || section === 'agents') && (company ? (scope ? <div key={company.id} className="min-w-0 space-y-3">
      {admin.scopeError && <PanelMessage error>{message(admin.scopeError)}</PanelMessage>}
      {(admin.scopeError || admin.error) && <PanelMessage>Ostatni odczyt może być nieaktualny. Odśwież dane przed zapisem.</PanelMessage>}
      {section === 'connections' ? <Connections admin={admin} company={company} scope={scope} /> :
        <Agents admin={admin} company={company} scope={scope} launcher={launcher} clearLauncher={clearLauncher}
          localName={localName} rememberName={rememberName} />}
    </div> : <PanelMessage error={!company.owned || !!admin.scopeError}>{!company.owned ? message('denied') :
      admin.scopeError ? <>{message(admin.scopeError)} <Button size="sm" variant="outline"
        onClick={admin.refreshScope}>Odśwież dane</Button></> : 'Pobieranie połączeń i agentów…'}</PanelMessage>) :
      <PanelMessage>{!admin.overview ? 'Oczekiwanie na katalog Paperclip…' : admin.overview.authorization !== 'authorized'
        ? message(admin.overview.authorization) : 'Dodaj lub wybierz organizację w karcie Organizacje.'}</PanelMessage>)}
    {section === 'history' && <HistoryCard scope={scope} projects={state.state === 'ready' ? state.value.projects : []} />}
    {section === 'settings' && <IntegrationSettings admin={admin} />}
    {section === 'overview' && <>
    <IntegrationStatus admin={admin}>
      <div role="status" className="min-w-0" aria-label="Połączenie wykonawcze Paperclip">
        <p className="mb-1 text-xs text-muted-foreground">DevStack Native</p>
        <StateBadge ready={nativeRunning || recentChannel}>
          {nativeRunning ? 'Potwierdzone dla aktywnej sesji' : recentChannel ? 'Kanał ostatnio potwierdzony' :
            integration?.state === 'blocked' ? 'Zablokowane' : 'Brak potwierdzenia połączenia'}
        </StateBadge>
      </div>
      <div role="status" aria-label="Stan wykonania Paperclip">
        <p className="mb-1 text-xs text-muted-foreground">Aktywne wykonania / kanały</p>
        <p className="flex flex-wrap items-center gap-2"><strong>{count ?? '—'} / {capacity ?? '—'}</strong>
          <span className="text-xs text-muted-foreground">{executionLabels[execution]}</span>
          {!capacity && <span className="text-xs text-muted-foreground">Liczba kanałów niepotwierdzona</span>}
        </p>
      </div>
      <div><p className="mb-1 text-xs text-muted-foreground">Blokada lokalna</p>
        <StateBadge>{admission ? admissionLabels[admission.mode] : 'Stan blokady niedostępny'}</StateBadge>
      </div>
    </IntegrationStatus>
    <AgentSessions sessions={sessions} onRequestStop={session => { if (session.run) void stopRun(session.run) }}
      capacity={capacity}>
      <div className="space-y-2 border-t pt-3">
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
      </div>
    </AgentSessions>
    </>}
  </div>
}
