import { useEffect, useState } from 'react'
import { AiPanel, type AccessProfile, type AiProject, type AiSession, type AiProvider, type DeveloperService,
  type ManagedAgent, type PanelList } from './ai-panel'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import { useChatDraft } from './use-chat-draft'

type Receipt = { session_id: string; project_id: string; agent_id: string; profile: AccessProfile;
  state: AiSession['state']; services?: DeveloperService[] }
type Snapshot = {
  agent?: string; agents: ManagedAgent[]; admin: boolean
  availability: { state: 'ready' | 'offline' | 'loading' | 'unknown'; models: string[] }
  projects: { id: string; name: string; eligible: boolean; developer_available: boolean;
    available_services: DeveloperService[] }[]
  sessions: Receipt[]; last_response?: Record<string, string>
}
type Reply = { state: 'idle' | 'streaming' | 'executing' | 'complete' | 'cancelled' | 'failed'
  response_id: string | null; text: string; tools: { tool: string; result: string }[]; error: string | null }
type Mutation = { op: string; project: string; agent?: string; session?: string; profile?: AccessProfile; error?: string }

const responseLabel: Record<Reply['state'], string> = {
  idle: 'Brak odpowiedzi', streaming: 'Odbieranie odpowiedzi', executing: 'Wykonywanie narzędzi w sesji',
  complete: 'Zakończono', cancelled: 'Anulowano odbiór odpowiedzi', failed: 'Żądanie nie powiodło się',
}
const terminal = (receipt: Receipt) => receipt.state === 'finished' || receipt.state === 'failed'

function useRead<T>(url: string | null, revision: number) {
  const [received, setReceived] = useState<{ url: string; revision: number; value?: T; error?: string }>()
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function read() {
      try {
        const value = await request<T>('GET', url!, undefined, undefined, controller.signal)
        if (!controller.signal.aborted) setReceived({ url: url!, revision, value })
      } catch {
        if (!controller.signal.aborted) setReceived({ url: url!, revision, error: 'Nie udało się potwierdzić stanu w DevStack.' })
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(read, document.hidden ? 10000 : 1500)
      }
    }
    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [url, revision])
  return received?.url === url ? received : undefined
}

export function LocalAiView({ csrf }: { csrf: string }) {
  const [revision, setRevision] = useState(0)
  const [project, setProject] = useState('')
  const [agent, setAgent] = useState('')
  const [modelChoice, setModelChoice] = useState('')
  const [mutation, setMutation] = useState<Mutation>()
  const state = useRead<Snapshot>('/api/ai/state', revision)
  const snapshot = state?.value
  const selectedAgent = snapshot?.agents.find(item => item.id === agent) ?? snapshot?.agents[0]
  const selected = snapshot?.projects.some(p => p.id === project) ? project : snapshot?.projects[0]?.id
  const assigned = (id: string) => snapshot?.sessions.find(row => row.agent_id === selectedAgent?.id && row.project_id === id && !terminal(row))
  const active = selected ? assigned(selected) : undefined
  const localModelSelected = !!selectedAgent && selectedAgent.id === snapshot?.agent
  const responseSessionId = localModelSelected ? active?.session_id ?? (selected && snapshot?.last_response?.[selected]) : undefined
  const response = useRead<Reply>(responseSessionId && selected && snapshot?.admin ? '/api/ai/response/' + selected + '/' + responseSessionId : null, revision)
  const busy = !!mutation && !mutation.error
  const enabled = !!snapshot?.admin && !busy
  const reply = response?.value
  const availability = snapshot?.availability
  const models = availability?.state === 'ready' ? availability.models : []
  const model = models.includes(modelChoice) ? modelChoice : models[0]
  const unavailable = state?.error ? { state: 'error' as const, message: state.error } : { state: 'loading' as const }
  const draftScope = snapshot && (snapshot.admin
    ? JSON.stringify([selectedAgent?.id, selected, active?.session_id]) : null)
  // Keep the visible draft while refreshing. Sending requires both reads from the current revision.
  const readsConfirmed = state?.revision === revision && response?.revision === revision
  const chatTarget = enabled && readsConfirmed && localModelSelected && selected && model && active?.state === 'authorized' && reply &&
    reply.state !== 'streaming' && reply.state !== 'executing'
    ? { project: selected, session: active.session_id, model }
    : undefined
  const draft = useChatDraft(draftScope, chatTarget)

  async function operate(op: string, body: Record<string, unknown>, target: Mutation) {
    draft.invalidateSubmission()
    setMutation(target)
    let failure: string | undefined
    const result = await runOperation('/api/ai/' + op, csrf, body, {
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
    {snapshot && !snapshot.admin && <p role="status">Przydziały, sesje i rozmowy wymagają zalogowania hasłem administratora.</p>}
    <AiPanel providers={providers} projectAccess={{
      agents: snapshot?.agents ?? [], selectedAgentId: selectedAgent?.id ?? null, projects,
      onAgentChange: id => {
        if (id !== selectedAgent?.id) draft.invalidateSubmission()
        setAgent(id)
      },
      selectedProjectId: selected ?? null, onProjectChange: id => {
        if (id !== selected) draft.invalidateSubmission()
        setProject(id)
      },
      onRequestProfileChange: snapshot?.admin ? change => {
        if (busy) return
        const target = { op: 'profile', project: change.projectId, agent: change.agentId, profile: change.profile }
        void operate('profile', { project: change.projectId, agent: change.agentId, profile: change.profile, services: change.services,
          previous: change.previousSessionId, generation: crypto.randomUUID().replaceAll('-', '') }, target)
      } : undefined,
    }} agentSessions={{ sessions, onRequestStop: snapshot?.admin ? id => {
      const row = snapshot.sessions.find(item => item.session_id === id)
      if (row && !busy) void operate('stop', { project: row.project_id, agent: row.agent_id, session: id },
        { op: 'stop', project: row.project_id, agent: row.agent_id, session: id })
    } : undefined }} />
    {snapshot?.admin && localModelSelected && <Card>
      <CardHeader><CardTitle aria-level={2}>Zadanie dla modelu</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <label className="block">Model<select value={model ?? ''} disabled={!models.length} onChange={e => setModelChoice(e.target.value)}
          className="block w-full rounded-md border bg-background p-2">
          {!models.length && <option value="">Brak dostępnego modelu</option>}
          {models.map(id => <option key={id}>{id}</option>)}
        </select></label>
        <label className="block">Polecenie<textarea maxLength={8192} value={draft.prompt} onChange={e => draft.edit(e.target.value)}
          className="block min-h-16 w-full rounded-md border bg-background p-2"/></label>
        <div className="flex flex-wrap gap-2"><Button disabled={!draft.canSubmit} onClick={() => {
          const submission = draft.takeSubmission()
          if (submission) void operate('chat', submission, { op: 'chat', project: submission.project })
        }}>Wyślij do modelu</Button>
          {selected && responseSessionId && reply?.state === 'streaming' && reply.response_id && <Button variant="outline" disabled={!enabled}
            onClick={() => void operate('cancel', { project: selected, session: responseSessionId, response: reply.response_id },
              { op: 'cancel', project: selected })}>Anuluj odpowiedź</Button>}</div>
        {!active && <p>Przydziel projekt, aby rozpocząć sesję.</p>}
        {response?.error && <p role="alert">{response.error}</p>}
        {mutation?.error && mutation.project === selected && <p role="alert">{mutation.error}</p>}
        {reply && reply.state !== 'idle' && <><p role="status">{responseLabel[reply.state]} {reply.error}</p>
          <pre className="whitespace-pre-wrap wrap-anywhere">{reply.text}</pre>
          <ul>{reply.tools.map((tool, i) => <li key={i}><strong>{tool.tool}</strong>
            <pre className="whitespace-pre-wrap wrap-anywhere">{tool.result}</pre></li>)}</ul></>}
      </CardContent>
    </Card>}
  </div>
}
