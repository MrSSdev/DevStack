import { useEffect, useState } from 'react'
import { AiPanel, type AccessProfile, type AiProject, type AiSession, type AiProvider, type DeveloperService,
  type ManagedAgent, type PanelList } from './ai-panel'
import { request, runOperation } from '@/lib/api'

type Receipt = { session_id: string; project_id: string; agent_id: string; profile: AccessProfile;
  state: AiSession['state']; services?: DeveloperService[] }
type Snapshot = {
  agents: ManagedAgent[]; admin: boolean
  availability: { state: 'ready' | 'offline' | 'loading' | 'unknown'; models: string[] }
  projects: { id: string; name: string; eligible: boolean; developer_available: boolean;
    available_services: DeveloperService[] }[]
  sessions: Receipt[]
}
type Mutation = { op: 'profile' | 'stop'; project: string; agent: string; session?: string; profile?: AccessProfile; error?: string }

const terminal = (receipt: Receipt) => receipt.state === 'finished' || receipt.state === 'failed'

function useAiState(revision: number) {
  const [received, setReceived] = useState<{ value?: Snapshot; error?: string }>()
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function read() {
      try {
        const value = await request<Snapshot>('GET', '/api/ai/state', undefined, undefined, controller.signal)
        if (!controller.signal.aborted) setReceived({ value })
      } catch {
        if (!controller.signal.aborted) setReceived({ error: 'Nie udało się potwierdzić stanu w DevStack.' })
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(read, document.hidden ? 10000 : 1500)
      }
    }
    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [revision])
  return received
}

export function LocalAiView({ csrf }: { csrf: string }) {
  const [revision, setRevision] = useState(0)
  const [project, setProject] = useState('')
  const [agent, setAgent] = useState('')
  const [mutation, setMutation] = useState<Mutation>()
  const state = useAiState(revision)
  const snapshot = state?.value
  const selectedAgent = snapshot?.agents.find(item => item.id === agent) ?? snapshot?.agents[0]
  const selected = snapshot?.projects.some(p => p.id === project) ? project : snapshot?.projects[0]?.id
  const assigned = (id: string) => snapshot?.sessions.find(row => row.agent_id === selectedAgent?.id && row.project_id === id && !terminal(row))
  const busy = !!mutation && !mutation.error
  const availability = snapshot?.availability
  const models = availability?.state === 'ready' ? availability.models : []
  const unavailable = state?.error ? { state: 'error' as const, message: state.error } : { state: 'loading' as const }

  async function operate(target: Mutation, body: Record<string, unknown>) {
    setMutation(target)
    let failure: string | undefined
    const result = await runOperation('/api/ai/' + target.op, csrf, body, {
      title: 'Operacja AI',
      onError: error => { failure = error instanceof Error ? error.message : 'Odmowa operacji.' },
    })
    setRevision(value => value + 1)
    if (result !== undefined) setMutation(undefined)
    else if (failure !== undefined) setMutation({ ...target, error: failure })
  }

  const providers: PanelList<AiProvider> = availability ? { state: 'ready', value: [{
    id: 'llama-cpp', name: 'Lokalny llama.cpp', state: availability.state,
    models: { state: 'ready', value: models.map(id => ({ id, name: id, state: 'ready' as const })) },
  } as AiProvider] } : unavailable
  const projects: PanelList<AiProject> = snapshot ? { state: 'ready', value: snapshot.projects.map(p => {
    const row = assigned(p.id)
    const transition = row && ['reserved', 'stopping', 'recovery_required'].includes(row.state)
    return { ...p, sessionId: row?.session_id ?? null, services: row?.services,
      developerAvailable: p.developer_available, availableServices: p.available_services,
      access: transition ? { state: 'unknown' } :
      !p.eligible && !row ? { state: 'error', message: 'Projekt wymaga gotowego, izolowanego środowiska Laravel.' } :
        { state: 'ready', value: row?.profile ?? 'none' },
      profileChange: mutation?.op === 'profile' && mutation.agent === selectedAgent?.id && mutation.project === p.id && mutation.profile ?
        (mutation.error ? { state: 'error', message: mutation.error } : { state: 'pending', profile: mutation.profile }) : undefined }
  }) } : unavailable
  const sessions: PanelList<AiSession> = snapshot ? { state: 'ready', value: snapshot.sessions.map(row => ({
    id: row.session_id, agentName: snapshot.agents.find(item => item.id === row.agent_id)?.name ?? row.agent_id, state: row.state,
    projectName: snapshot.projects.find(p => p.id === row.project_id)?.name ?? row.project_id,
    stop: mutation?.op === 'stop' && mutation.session === row.session_id ?
      (mutation.error ? { state: 'error', message: mutation.error, canRetry: true } : { state: 'pending' }) :
      { state: snapshot.admin && !busy ? 'available' : 'unavailable' },
  })) } : unavailable

  return <div className="space-y-3">
    {snapshot && !snapshot.admin && <p role="status">Przydziały i sesje wymagają zalogowania hasłem administratora.</p>}
    <AiPanel providers={providers} projectAccess={{
      agents: snapshot?.agents ?? [], selectedAgentId: selectedAgent?.id ?? null, projects,
      onAgentChange: setAgent,
      selectedProjectId: selected ?? null, onProjectChange: setProject,
      onRequestProfileChange: snapshot?.admin ? change => {
        if (busy) return
        const target = { op: 'profile' as const, project: change.projectId, agent: change.agentId, profile: change.profile }
        void operate(target, { project: change.projectId, agent: change.agentId, profile: change.profile, services: change.services,
          previous: change.previousSessionId, generation: crypto.randomUUID().replaceAll('-', '') })
      } : undefined,
    }} agentSessions={{ sessions, onRequestStop: snapshot?.admin ? id => {
      const row = snapshot.sessions.find(item => item.session_id === id)
      if (row && !busy) void operate({ op: 'stop', project: row.project_id, agent: row.agent_id, session: id },
        { project: row.project_id, agent: row.agent_id, session: id })
    } : undefined }} />
  </div>
}
