import { useEffect, useId, useRef, useState } from 'react'
import { AiPanel, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge, type UnavailableRead } from './ai-panel/panel-state'
import { PaperclipAccess } from './ai-panel/paperclip-access'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { selectedServiceChange, capChangeNeedsDrain, confirmsCapChange, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  type PaperclipSnapshot, type ProjectCapChange, type RunTarget } from '@/lib/paperclip-panel'

const integrationLabels = { blocked: 'Zablokowana', unknown: 'Stan nieznany', verified: 'Zweryfikowana' }
const readTimeoutMs = 10000
const snapshotMaxAgeMs = 5000
type Observation = UnavailableRead | { state: 'ready'; value: PaperclipSnapshot; expiresAt: number }

export function LocalAiView({ csrf }: { csrf: string }) {
  const title = useId()
  const [observation, setObservation] = useState<Observation>({ state: 'loading' })
  const [pending, setPending] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState<string>()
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
      <CardHeader><CardTitle id={title} aria-level={2}>Integracja Paperclip</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {state.state === 'ready' ? <div role="status"><StateBadge ready={state.value.integration.state === 'verified'}>
          {integrationLabels[state.value.integration.state]}
        </StateBadge></div> : <ReadNotice read={state} />}
        {error && <PanelMessage error>{error}</PanelMessage>}
      </CardContent>
    </Card>
  </section>}
  projectAccess={<PaperclipAccess state={state} pending={pending} onRequest={changeCap} />}
  agentSessions={{ sessions, onRequestStop: session => { if (session.run) stopRun(session.run) } }} />
}
