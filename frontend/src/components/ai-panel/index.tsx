import type { ReactNode } from 'react'
import { PageHeader } from '@/components/page-header'
import { AgentSessions, type AgentSessionsProps } from './agent-sessions'

export { AgentSessions }
export { ProjectAccess } from './project-access'
export { ProviderModelStatus } from './provider-model-status'
export type { AiSession, AgentSessionsProps } from './agent-sessions'
export type { AiProject, AccessProfile, DeveloperService, ManagedAgent, ProfileChangeRequest, ProjectAccessProps } from './project-access'
export type { AiModel, AiProvider } from './provider-model-status'
export type { PanelList, PanelRead } from './panel-state'

export type AiPanelProps = {
  status: ReactNode
  projectAccess: ReactNode
  agentSessions: AgentSessionsProps
}

export function AiPanel({ status, projectAccess, agentSessions }: AiPanelProps) {
  return <div className="min-w-0 space-y-3">
    <PageHeader title="Panel AI" />
    {status}
    <div className="grid items-start gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      {projectAccess}
      <AgentSessions {...agentSessions} />
    </div>
  </div>
}
