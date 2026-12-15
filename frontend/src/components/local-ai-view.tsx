import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AiPanel, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge, type UnavailableRead } from './ai-panel/panel-state'
import { PaperclipAccess } from './ai-panel/paperclip-access'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { paperclipSessionAccess, paperclipAdmission, paperclipExecutionState, paperclipPanelUrl, confirmsAdmission, selectedServiceChange, capChangeNeedsDrain, confirmsCapChange, confirmsNativeGrant, nativeGrantChange, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  paperclipMapping, isPaperclipProjectId, confirmsMapping,
  type AdmissionChange, type MappingChange, type PaperclipSnapshot, type ProjectCapChange, type RunTarget } from '@/lib/paperclip-panel'

const admissionLabels = { open: 'Brak lokalnej blokady', draining: 'Wstrzymane, zatrzymanie niepotwierdzone',
  off: 'Wstrzymane, zatrzymanie potwierdzone' }
const executionLabels = { running: 'Wykonanie potwierdzone', idle: 'Brak aktywnych sesji', unknown: 'Niepotwierdzone' }
const readTimeoutMs = 10000
const snapshotMaxAgeMs = 5000
type Observation = UnavailableRead | { state: 'ready'; value: PaperclipSnapshot; expiresAt: number }

export function LocalAiView({ csrf }: { csrf: string }) {
  const title = useId()
  const [observation, setObservation] = useState<Observation>({ state: 'loading' })
  const [mappingChoice, setMappingChoice] = useState<{ project: string; revision: string }>()
  const [paperclipUuid, setPaperclipUuid] = useState('')
  const [companyUuid, setCompanyUuid] = useState('')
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

  function changeCap(change: ProjectCapChange) {
    const snapshot = freshSnapshot()
    const project = snapshot?.projects.find(item => item.project_id === change.project_id)
    const cap = project?.cap
    if (!snapshot || !project || !cap || cap.revision !== change.previous_revision) return
    if (change.activation_revision !== undefined) {
      const current = nativeGrantChange(snapshot, project)
      if (!current || current.activation_revision !== change.activation_revision || current.profile !== change.profile) return
      const failure = 'Nie potwierdzono aktywacji przydziału. Odśwież stan dostępu do projektu.'
      void operate(() => runOperation(paperclipRoutes.access, csrf, change, {
        title: 'Aktywacja przydziału Paperclip',
        onResult: reply => {
          if (!confirmsNativeGrant(reply, change)) throw new Error(failure)
          return 'Przydział Paperclip jest aktywny'
        },
        formatError: () => new Error(failure),
      }), failure)
      return
    }
    const selection = change.services ? selectedServiceChange(project, snapshot.integration, change) : undefined
    if (change.services ? !selection : !project.set_cap_profiles.includes(change.profile)) return
    const serviceName = selection?.service === 'dependencies' ? 'publiczne zależności' :
      selection?.service === 'mariadb' ? 'bazę MariaDB projektu' :
      selection?.service === 'private_mail' ? 'prywatną skrzynkę testową' : 'przeglądarkę'
    const failure = selection?.action === 'off' ? `Nie potwierdzono cofnięcia zgody na ${serviceName} i zakończenia pracy.` :
      selection?.action === 'on' ? `Nie potwierdzono zgody na ${serviceName}. Sprawdź stan projektu po odświeżeniu.` :
      change.profile === 'none' ? 'Nie potwierdzono cofnięcia dostępu i zakończenia sesji projektu.' :
      capChangeNeedsDrain(cap.profile, change.profile) ? 'Nie potwierdzono obniżenia limitu i zakończenia sesji projektu.' :
        'Nie potwierdzono zmiany limitu dostępu. Sprawdź stan projektu po odświeżeniu.'
    void operate(() => runOperation(paperclipRoutes.access, csrf, change, {
      title: selection ? `Zmiana zgody na ${serviceName}` : 'Zmiana limitu dostępu',
      onResult: reply => {
        if (!confirmsCapChange(reply, change, cap.profile, selection)) throw new Error(failure)
        if (selection) return `${selection.action === 'on' ? 'Zapisano' : 'Cofnięto'} zgodę na ${serviceName}`
        return change.profile === 'none' ? 'Cofnięto dostęp do projektu' : 'Potwierdzono zmianę limitu dostępu'
      },
      formatError: () => new Error(failure),
    }), failure)
  }

  const mapping = paperclipMapping(freshSnapshot())
  const mappedProject = mappingChoice?.revision === mapping?.revision &&
    mapping?.projects.find(project => project.project_id === mappingChoice?.project)
  const uuid = paperclipUuid.trim()
  const company = companyUuid.trim()
  const canLink = mappedProject && isPaperclipProjectId(uuid) &&
    (!mappedProject.paperclip_company_id || isPaperclipProjectId(company)) &&
    (uuid !== mappedProject.paperclip_project_id || (!!mappedProject.paperclip_company_id && company !== mappedProject.paperclip_company_id))

  function changeMapping(remote: string | null) {
    const current = paperclipMapping(freshSnapshot())
    const project = current?.projects.find(item => item.project_id === mappingChoice?.project)
    if (!current || mappingChoice?.revision !== current.revision || current.needs_revoke || !project || project.needs_revoke ||
        (remote === null ? !project.paperclip_project_id : !canLink || remote !== uuid)) return
    const change: MappingChange = { project_id: project.project_id, paperclip_project_id: remote,
      ...(remote && project.paperclip_company_id ? { paperclip_company_id: company } : {}),
      previous_revision: current.revision }
    const failure = 'Nie potwierdzono zmiany powiązania projektu. Sprawdź stan po odświeżeniu.'
    void operate(() => runOperation(paperclipRoutes.mapping, csrf, change, {
      title: 'Powiązanie projektu Paperclip',
      onResult: reply => {
        if (!confirmsMapping(reply, change)) throw new Error(failure)
        setPaperclipUuid('')
        setMappingChoice(undefined)
        return remote === null ? 'Usunięto powiązanie projektu' : 'Zapisano powiązanie projektu'
      },
    }), failure)
  }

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
        state.value.projects.find(project => project.project_id === run.project_id)?.name ?? run.project_id,
      state: run.state,
      stop: { state: run.state === 'stopping' || stopping.some(target => samePaperclipRun(run, target))
        ? 'pending' : run.can_stop && !changing ? 'available' : 'unavailable' },
    })) }

  return <AiPanel status={<section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader>
        <CardTitle id={title} aria-level={2}>Integracja Paperclip</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <a className="inline-flex min-h-11 items-center gap-1 text-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring"
          href={paperclipPanelUrl} target="_blank" rel="noopener noreferrer">
          Otwórz panel Paperclip <span className="sr-only">(nowa karta)</span>
        </a>
        {state.state === 'ready' ? <>
          <div role="status" aria-label="Połączenie wykonawcze Paperclip" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Połączenie wykonawcze</span>
            <StateBadge ready={execution === 'running' || recentChannel}>
              {execution === 'running' ? 'Potwierdzone dla aktywnej sesji' :
                recentChannel ? 'Kanał ostatnio potwierdzony' :
                idleOpen ? 'Brak świeżego sygnału podczas bezczynności' : 'Brak potwierdzenia połączenia'}
            </StateBadge>
          </div>
          <div role="status" aria-label="Stan wykonania Paperclip" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Stan wykonania</span>
            <StateBadge ready={execution === 'running'}>{executionLabels[execution]}</StateBadge>
          </div>
          <div role="status" aria-label="Gotowość modeli" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Gotowość modeli Codex i Qwen</span><StateBadge>Stan nieznany</StateBadge>
          </div>
          <p className="wrap-anywhere text-sm text-muted-foreground">
            {recentChannel && 'Przy ostatnim odczycie sygnał wykonawcy miał mniej niż 30 sekund. '}
            W Paperclip wybierz Environments → Test provider, aby sprawdzić środowisko bez uruchamiania modelu.
            Gotowość modelu sprawdź w konfiguracji agenta w Paperclip.
          </p>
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
          {admissionChange.action === 'enable' ? 'Zdejmij lokalną blokadę DevStack' : admission?.mode === 'draining' ?
            'Ponów zatrzymanie sesji w DevStack' : 'Zablokuj lokalnie i zatrzymaj sesje'}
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
        <section className="space-y-2 border-t pt-3" aria-label="Powiązanie projektu Paperclip">
          <h3 className="text-sm font-semibold">Powiązanie projektu Paperclip</h3>
          {!mapping ? <p className="text-sm text-muted-foreground">Aby zmienić powiązanie, włącz lokalną blokadę DevStack i zakończ aktywne sesje.</p> :
          mapping.needs_revoke ? <p className="text-sm text-muted-foreground">Zmiana powiązań jest zablokowana. Sprawdź stan sesji oraz przydziałów Paperclip i odśwież panel.</p> :
          mapping.projects.length === 0 ? <p className="text-sm text-muted-foreground">Nie ma jeszcze gotowego, izolowanego projektu Laravel z SQLite lub MariaDB.</p> :
          <form className="space-y-2" onSubmit={event => { event.preventDefault(); changeMapping(uuid) }}>
            <label className="block space-y-1 text-sm">
              <span>Projekt DevStack</span>
              <select className="block h-8 w-full rounded-md border bg-background px-2" value={mappedProject ? mappedProject.project_id : ''}
                disabled={pending} onChange={event => {
                  setMappingChoice({ project: event.target.value, revision: mapping.revision })
                  setPaperclipUuid('')
                  setCompanyUuid(mapping.projects.find(item => item.project_id === event.target.value)?.paperclip_company_id ?? '')
                }}>
                <option value="">Wybierz projekt</option>
                {mapping.projects.map(item => <option key={item.project_id} value={item.project_id}>{item.name}</option>)}
              </select>
            </label>
            {mappedProject && mappedProject.paperclip_project_id && <p className="break-all text-sm">Obecny UUID projektu {mappedProject.paperclip_project_id}</p>}
            {mappedProject && mappedProject.needs_revoke && <p className="text-sm text-muted-foreground">
              Najpierw cofnij dostęp Paperclip do wybranego projektu. Pozostałe powiązania zachowają swoje uprawnienia.
            </p>}
            {mappedProject && mappedProject.paperclip_project_id && mappedProject.paperclip_company_id &&
              <p className="break-all text-sm">Obecny UUID organizacji {mappedProject.paperclip_company_id}</p>}
            {mappedProject && !mappedProject.needs_revoke && <>
              {mappedProject.paperclip_company_id && <>
                <label className="block space-y-1 text-sm">
                  <span>UUID organizacji Paperclip</span>
                  <Input value={companyUuid} onChange={event => setCompanyUuid(event.target.value)}
                    disabled={pending} autoComplete="off" spellCheck={false} />
                </label>
                <p className="text-sm text-muted-foreground">Sprawdź, czy oba UUID pochodzą z tej samej organizacji.
                  Zapis umożliwia organizacji rozmowy bez dostępu do plików. Dostęp do projektu przyznasz osobno.</p>
              </>}
              <label className="block space-y-1 text-sm">
                <span>UUID projektu z Paperclip</span>
                <Input value={paperclipUuid} onChange={event => setPaperclipUuid(event.target.value)}
                  disabled={pending} maxLength={36} autoComplete="off" spellCheck={false} />
              </label>
              <p className="text-sm text-muted-foreground">Skopiuj UUID z projektu w Paperclip. Powiązanie nie przyznaje dostępu. Paperclip sprawdzi przydział projektu przy uruchomieniu zadania.</p>
              <div className="flex flex-wrap gap-2">
                <Button type="submit" size="sm" disabled={pending || !canLink}>
                  Zapisz powiązanie
                </Button>
                {mappedProject.paperclip_project_id && <Button type="button" size="sm" variant="outline" disabled={pending}
                  onClick={() => changeMapping(null)}>Usuń powiązanie</Button>}
              </div>
            </>}
          </form>}
        </section>
        {error && <PanelMessage error>{error}</PanelMessage>}
      </CardContent>
    </Card>
  </section>}
  projectAccess={<PaperclipAccess state={state} pending={pending} onRequest={changeCap} />}
  agentSessions={{ sessions, onRequestStop: session => { if (session.run) stopRun(session.run) } }} />
}
