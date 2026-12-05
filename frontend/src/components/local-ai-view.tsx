import { useEffect, useId, useRef, useState } from 'react'
import { AiPanel, type AiSession, type PanelList, type PanelRead } from './ai-panel'
import { PanelMessage, ReadNotice, StateBadge } from './ai-panel/panel-state'
import { PaperclipAccess } from './ai-panel/paperclip-access'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { capChangeNeedsDrain, confirmsCapChange, confirmedStopOutcome, isPaperclipSnapshot, paperclipRoutes, samePaperclipRun,
  type PaperclipSnapshot, type ProjectCapChange, type RunTarget } from '@/lib/paperclip-panel'

const integrationLabels = { blocked: 'Zablokowana', unknown: 'Stan nieznany', verified: 'Zweryfikowana' }

export function LocalAiView({ csrf }: { csrf: string }) {
  const title = useId()
  const [state, setState] = useState<PanelRead<PaperclipSnapshot>>({ state: 'loading' })
  const [pending, setPending] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState<string>()
  const mutation = useRef(false)
  const readGeneration = useRef(0)

  useEffect(() => {
    if (pending) return
    const controller = new AbortController()
    const generation = readGeneration.current
    let timer: ReturnType<typeof setTimeout>
    const stale = () => controller.signal.aborted || generation !== readGeneration.current
    async function poll() {
      try {
        const reply = await request<unknown>('GET', paperclipRoutes.state, undefined, undefined, controller.signal)
        if (!stale()) setState(isPaperclipSnapshot(reply) ? { state: 'ready', value: reply } : { state: 'unknown' })
      } catch {
        if (!stale()) setState({ state: 'unknown' })
      } finally {
        if (!stale()) timer = setTimeout(poll, document.hidden ? 10000 : 1500)
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [pending, refresh])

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
      setState({ state: 'loading' })
      mutation.current = false
      setPending(false)
      setRefresh(value => value + 1)
    }
  }

  const snapshot = state.state === 'ready' ? state.value : undefined

  function changeCap(change: ProjectCapChange) {
    const project = snapshot?.projects.find(item => item.project_id === change.project_id)
    const cap = project?.cap
    if (!cap || cap.revision !== change.previous_revision || !project.set_cap_profiles.includes(change.profile)) return
    const failure = change.profile === 'none' ? 'Nie potwierdzono cofnięcia dostępu i zakończenia sesji projektu.' :
      capChangeNeedsDrain(cap.profile, change.profile) ? 'Nie potwierdzono obniżenia limitu i zakończenia sesji projektu.' :
        'Nie potwierdzono zmiany limitu dostępu. Sprawdź stan projektu po odświeżeniu.'
    void operate(() => runOperation(paperclipRoutes.access, csrf, change, {
      title: 'Zmiana limitu dostępu',
      onResult: reply => {
        if (!confirmsCapChange(reply, change, cap.profile)) throw new Error(failure)
        return change.profile === 'none' ? 'Cofnięto dostęp do projektu' : 'Potwierdzono zmianę limitu dostępu'
      },
      formatError: () => new Error(failure),
    }), failure)
  }

  function stopRun(target: RunTarget) {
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
  projectAccess={<PaperclipAccess projects={state.state === 'ready' ? { state: 'ready', value: state.value.projects } : state}
    pending={pending} onRequest={changeCap} />}
  agentSessions={{ sessions, onRequestStop: session => { if (session.run) stopRun(session.run) } }} />
}
