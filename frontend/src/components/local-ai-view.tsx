import { useEffect, useId, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Button } from '@/components/ui/button'
import { AiPanel, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge, type UnavailableRead } from './ai-panel/panel-state'
import { PaperclipAccess } from './ai-panel/paperclip-access'
import { PaperclipSettings } from './ai-panel/paperclip-settings'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { paperclipAdmission, paperclipExecutionObserved, confirmsAdmission, selectedServiceChange, capChangeNeedsDrain, confirmsCapChange, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  paperclipOwnerRecoveryAvailable,
  type AdmissionChange, type PaperclipSnapshot, type ProjectCapChange, type RunTarget } from '@/lib/paperclip-panel'

const admissionLabels = { open: 'Bez blokady administracyjnej', draining: 'Wstrzymane, zatrzymanie niepotwierdzone',
  off: 'Wstrzymane, zatrzymanie potwierdzone' }
const readTimeoutMs = 10000
const snapshotMaxAgeMs = 5000
type Observation = UnavailableRead | { state: 'ready'; value: PaperclipSnapshot; expiresAt: number }

export function LocalAiView({ csrf }: { csrf: string }) {
  const title = useId()
  const [observation, setObservation] = useState<Observation>({ state: 'loading' })
  const [pending, setPending] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState<string>()
  const [admissionSelection, setAdmissionSelection] = useState<AdmissionChange | null>(null)
  const cancelAdmission = useRef<HTMLButtonElement>(null)
  const mutation = useRef(false)
  const readGeneration = useRef(0)

  useEffect(() => {
    if (pending) return
    const generation = readGeneration.current
    let cancelled = false
    let controller: AbortController | undefined
    let pollTimer: ReturnType<typeof setTimeout>
    let deadline: ReturnType<typeof setTimeout>
    const stale = () => cancelled || generation !== readGeneration.current
    async function poll() {
      const read = new AbortController()
      controller = read
      deadline = setTimeout(() => read.abort(), readTimeoutMs)
      try {
        const reply = await request<unknown>('GET', paperclipRoutes.state, undefined, undefined, read.signal)
        if (!stale() && !read.signal.aborted) setObservation(isPaperclipSnapshot(reply)
          ? { state: 'ready', value: reply, expiresAt: performance.now() + snapshotMaxAgeMs } : { state: 'unknown' })
      } catch {
        if (!stale()) setObservation({ state: 'unknown' })
      } finally {
        clearTimeout(deadline)
        if (!stale()) pollTimer = setTimeout(poll, document.hidden ? 10000 : 1500)
      }
    }
    void poll()
    return () => {
      cancelled = true
      controller?.abort()
      clearTimeout(deadline)
      clearTimeout(pollTimer)
    }
  }, [pending, refresh])

  useEffect(() => {
    if (observation.state !== 'ready') return
    const timer = setTimeout(() => setObservation(current => current === observation ? { state: 'unknown' } : current),
      Math.max(0, observation.expiresAt - performance.now()))
    return () => clearTimeout(timer)
  }, [observation])

  async function operate(action: () => Promise<unknown>, failure: string) {
    if (mutation.current) return
    mutation.current = true
    ++readGeneration.current
    setPending(true)
    setError(undefined)
    try {
      if (await action() === undefined) setError(failure)
    } finally {
      // Refresh capabilities and receipts before accepting another command.
      setObservation({ state: 'loading' })
      mutation.current = false
      setPending(false)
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
    if (!snapshot || !cap || cap.revision !== change.previous_revision) return
    const selection = change.services ? selectedServiceChange(project, snapshot.integration, change) : undefined
    if (change.services ? !selection : !project.set_cap_profiles.includes(change.profile)) return
    const serviceName = selection?.service === 'private_mail' ? 'prywatną skrzynkę testową' : 'przeglądarkę'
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

  function stopRun(target: RunTarget) {
    const snapshot = freshSnapshot()
    if (snapshot?.active.state !== 'confirmed' || !snapshot.active.runs.some(run =>
      samePaperclipRun(run, target) && run.can_stop && run.state !== 'stopping')) return
    const failure = `Nie potwierdzono zatrzymania uruchomienia ${target.run_id}.`
    void operate(() => runOperation(paperclipRoutes.stop, csrf, target, {
      title: 'Zatrzymywanie uruchomienia',
      onResult: reply => {
        const outcome = confirmedStopOutcome(reply, target)
        if (!outcome) throw new Error(failure)
        const title = `${outcome.label} · ${target.run_id}`
        return outcome.stopped ? title : { kind: 'info', title }
      },
      formatError: () => new Error(failure),
    }), failure)
  }

  const executionObserved = paperclipExecutionObserved(state.state === 'ready' ? state.value : undefined)
  const admission = paperclipAdmission(freshSnapshot())
  const admissionChange = admission?.change
  const currentSelection = admissionSelection && admissionChange?.action === admissionSelection.action &&
    admissionChange.previous_revision === admissionSelection.previous_revision ? admissionSelection : null
  const enabling = currentSelection?.action === 'enable'

  function changeAdmission() {
    if (!currentSelection) return
    const change = currentSelection
    setAdmissionSelection(null)
    const failure = change.action === 'enable' ? 'Nie potwierdzono zdjęcia blokady Paperclip.' :
      'Nie potwierdzono zatrzymania wszystkich uruchomień Paperclip. Sprawdź stan blokady po odświeżeniu.'
    const title = change.action === 'enable' ? 'Zdejmowanie blokady Paperclip' : 'Wstrzymywanie uruchomień Paperclip'
    void operate(() => runOperation(paperclipRoutes.maintenance, csrf, change, {
      title,
      onResult: reply => {
        if (!confirmsAdmission(reply, change)) throw new Error(failure)
        return change.action === 'enable' ? 'Zdjęto blokadę Paperclip' : 'Potwierdzono zatrzymanie uruchomień Paperclip'
      },
      formatError: () => new Error(failure),
    }), failure)
  }

  const sessions: PanelList<AiSession> = state.state !== 'ready' ? state : state.value.active.state === 'unknown' ?
    { state: 'unknown' } : { state: 'ready', value: state.value.active.runs.map(run => ({
      id: run.session_id,
      run: { project_id: run.project_id, session_id: run.session_id, run_id: run.run_id },
      agentName: 'Paperclip',
      projectName: state.value.projects.find(project => project.project_id === run.project_id)?.name ?? run.project_id,
      state: run.state,
      stop: { state: run.can_stop && !pending ? 'available' : 'unavailable' },
    })) }

  return <AiPanel status={<section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle id={title} aria-level={2}>Integracja Paperclip</CardTitle>
        <PaperclipSettings csrf={csrf} recoveryAvailable={paperclipOwnerRecoveryAvailable(freshSnapshot())} />
      </CardHeader>
      <CardContent className="space-y-3">
        {state.state === 'ready' ? <>
          <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Połączenie wykonawcze</span>
            <StateBadge ready={executionObserved}>
              {executionObserved ? 'Wykonanie potwierdzone' : 'Niepotwierdzone'}
            </StateBadge>
          </div>
          {!executionObserved && <p className="wrap-anywhere text-sm text-muted-foreground">
            DevStack potwierdza wykonanie na podstawie aktywnej sesji. Brak potwierdzenia nie oznacza rozłączenia Paperclip.
          </p>}
          <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Blokada lokalna (DevStack)</span><StateBadge ready={admission?.mode === 'off'}>
              {admission ? admissionLabels[admission.mode] : 'Stan blokady niedostępny'}
            </StateBadge>
          </div>
        </> : state.state === 'loading' ? <ReadNotice read={state} /> :
          <PanelMessage>Stan połączenia i blokady niedostępny.</PanelMessage>}
        {admissionChange && <Button type="button" variant="outline" size="sm" disabled={pending}
          className="h-auto min-h-8 max-w-full whitespace-normal py-1" onClick={() => setAdmissionSelection(admissionChange)}>
          {admissionChange.action === 'enable' ? 'Zdejmij blokadę Paperclip' : admission?.mode === 'draining' ?
            'Ponów zatrzymanie Paperclip' : 'Wstrzymaj i zatrzymaj uruchomienia Paperclip'}
        </Button>}
        <AlertDialog.Root open={!!currentSelection} onOpenChange={open => { if (!open) setAdmissionSelection(null) }}>
          <AlertDialog.Portal>
            <AlertDialog.Backdrop className="fixed inset-0 z-50 bg-black/50" />
            <AlertDialog.Popup initialFocus={cancelAdmission}
              className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-3 rounded-xl border bg-card p-4 shadow-xl">
              <AlertDialog.Title className="font-semibold">
                {enabling ? 'Zdjąć blokadę Paperclip?' : 'Zatrzymać wszystkie uruchomienia Paperclip?'}
              </AlertDialog.Title>
              <AlertDialog.Description className="text-sm text-muted-foreground">
                {enabling ? 'Nowe uruchomienia nadal wymagają zgody dla projektu i ważnego uprawnienia.' :
                  'Panel wstrzyma nowe uruchomienia Paperclip i zweryfikuje zakończenie bieżących.'}
              </AlertDialog.Description>
              <div className="flex flex-wrap justify-end gap-2">
                <AlertDialog.Close render={<Button ref={cancelAdmission} type="button" variant="outline" />}>Anuluj</AlertDialog.Close>
                <Button type="button" variant={enabling ? 'default' : 'destructive'} disabled={pending}
                  onClick={changeAdmission}>{enabling ? 'Potwierdź zdjęcie blokady' : 'Potwierdź zatrzymanie'}</Button>
              </div>
            </AlertDialog.Popup>
          </AlertDialog.Portal>
        </AlertDialog.Root>
        {error && <PanelMessage error>{error}</PanelMessage>}
      </CardContent>
    </Card>
  </section>}
  projectAccess={<PaperclipAccess state={state} pending={pending} onRequest={changeCap} />}
  agentSessions={{ sessions, onRequestStop: session => { if (session.run) stopRun(session.run) } }} />
}
