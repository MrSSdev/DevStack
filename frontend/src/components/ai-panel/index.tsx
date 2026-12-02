import { PageHeader } from '@/components/page-header'
import { AgentSessions, type AgentSessionsProps } from './agent-sessions'
import { ProjectAccess, type ProjectAccessProps } from './project-access'
import { ProviderModelStatus, type AiProvider } from './provider-model-status'
import type { PanelList } from './panel-state'

export { AgentSessions, ProjectAccess, ProviderModelStatus }
export type { AiSession, AgentSessionsProps } from './agent-sessions'
export type { AiProject, AccessProfile, DeveloperService, ManagedAgent, ProfileChangeRequest, ProjectAccessProps } from './project-access'
export type { AiModel, AiProvider } from './provider-model-status'
export type { PanelList, PanelRead } from './panel-state'

export type AiPanelProps = {
  providers: PanelList<AiProvider>
  projectAccess: ProjectAccessProps
  agentSessions: AgentSessionsProps
}

export function AiPanel({ providers, projectAccess, agentSessions }: AiPanelProps) {
  return <div className="min-w-0 space-y-3">
    <PageHeader title="Panel AI" />
    <ProviderModelStatus providers={providers} />
    <div className="grid items-start gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <ProjectAccess {...projectAccess} />
      <AgentSessions {...agentSessions} />
    </div>
  </div>
}
