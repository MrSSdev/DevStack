import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  AiPanel, ProjectAccess, ProviderModelStatus, type AiProvider, type AiProject, type AiSession, type PanelList,
  type PanelRead, type ProfileChangeRequest,
} from '@/components/ai-panel'
import '@/index.css'

const query = new URLSearchParams(location.search)
document.documentElement.classList.toggle('dark', query.get('theme') === 'dark')
const ready = <T,>(value: T): PanelRead<T> => ({ state: 'ready', value })

const providers: PanelList<AiProvider> = ready([
  { id: 'local', name: 'Dostawca lokalny', state: 'ready', models: ready([
    { id: 'small', name: 'Model do pracy z kodem', state: 'ready' },
    { id: 'long', name: 'Model-' + 'bardzodługiidentyfikator'.repeat(4), state: 'unknown' },
  ]) },
  { id: 'remote', name: 'Dostawca zdalny', state: 'offline' },
])
const projects: AiProject[] = ([
  { id: 'alpha', name: 'Katalog usług', access: ready('read-only'), sessionId: 'first-assignment' },
  { id: 'beta', name: 'Dokumentacja', access: ready('none') },
  { id: 'gamma', name: 'Projekt o nieznanym dostępie', access: { state: 'unknown' } },
] satisfies Omit<AiProject, 'developerAvailable' | 'availableServices'>[]).map(project => ({
  ...project, developerAvailable: true, availableServices: [],
}))
const sessions: AiSession[] = [
  { id: 'session-alpha', agentName: 'Agent A', projectName: 'Katalog usług', state: 'running', stop: { state: 'available' } },
  { id: 'session-beta', agentName: 'Agent B', projectName: 'Dokumentacja', state: 'running', stop: { state: 'available' } },
  { id: 'session-gamma', agentName: 'Agent C', projectName: 'Katalog usług', state: 'recovery_required', stop: { state: 'unavailable' } },
  { id: 'session-delta', agentName: 'Agent D', projectName: 'Dokumentacja', state: 'finished', stop: { state: 'unavailable' } },
]

const profileRequests: ProfileChangeRequest[] = []
const stopRequests: string[] = []
declare global {
  interface Window {
    aiPanelFixture: {
      profileRequests: ProfileChangeRequest[]
      stopRequests: string[]
      replaceGrant: () => void
      settleProfile: (result: 'confirm' | 'error') => void
      settleStop: (result: 'confirm' | 'error') => void
      refreshSession: (id: string, result: 'finished' | 'removed') => void
    }
  }
}

function Fixture() {
  const [selectedProjectId, setProject] = useState('alpha')
  const [projectData, setProjects] = useState(projects)
  const [sessionData, setSessions] = useState(sessions)
  const agent = { id: 'agent-a', name: 'Agent A' }

  function requestProfile(request: ProfileChangeRequest) {
    profileRequests.push(request)
    setProjects(items => items.map(item => item.id === request.projectId
      ? { ...item, profileChange: { state: 'pending', profile: request.profile } }
      : item))
  }

  function requestStop({ id }: AiSession) {
    stopRequests.push(id)
    setSessions(items => items.map(item => item.id === id ? { ...item, stop: { state: 'pending' } } : item))
  }

  window.aiPanelFixture = {
    profileRequests,
    stopRequests,
    replaceGrant: () => setProjects(items => items.map(item => item.id === 'alpha'
      ? { ...item, sessionId: 'second-assignment' } : item)),
    settleProfile: (result) => {
      const request = profileRequests.at(-1)
      setProjects(items => items.map(item => {
        if (item.id !== request?.projectId || item.profileChange?.state !== 'pending') return item
        return result === 'confirm'
          ? { ...item, access: ready(request.profile), profileChange: undefined }
          : { ...item, profileChange: { state: 'error' } }
      }))
    },
    settleStop: (result) => {
      setSessions(items => items.map(item => {
        if (item.id !== stopRequests.at(-1) || item.stop.state !== 'pending') return item
        return result === 'confirm'
          ? { ...item, state: 'finished', stop: { state: 'unavailable' } }
          : { ...item, stop: { state: 'error', canRetry: true } }
      }))
    },
    refreshSession: (id, result) => {
      setSessions(items => result === 'removed'
        ? items.filter(item => item.id !== id)
        : items.map(item => item.id === id
          ? { ...item, state: 'finished', stop: { state: 'unavailable' } }
          : item))
    },
  }

  return <AiPanel status={<ProviderModelStatus providers={providers} />}
    projectAccess={<ProjectAccess agents={[agent]} selectedAgentId={agent.id} onAgentChange={() => {}}
      projects={ready(projectData)} selectedProjectId={selectedProjectId} onProjectChange={setProject}
      onRequestProfileChange={requestProfile} />}
    agentSessions={{ sessions: ready(sessionData), onRequestStop: requestStop }} />
}

createRoot(document.getElementById('root')!).render(<Fixture />)
