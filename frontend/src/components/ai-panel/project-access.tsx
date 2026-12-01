import { useId, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { PanelMessage, ReadNotice, type PanelList, type PanelRead } from './panel-state'

const profileIds = ['none', 'read-only', 'developer'] as const

export type AccessProfile = typeof profileIds[number]

const profiles: Record<AccessProfile, { name: string; description: string }> = {
  none: { name: 'Brak dostępu', description: 'Agent nie ma dostępu do plików projektu.' },
  'read-only': { name: 'Tylko odczyt', description: 'Agent może odczytywać pliki projektu.' },
  developer: { name: 'Deweloper', description: 'Agent może odczytywać i zapisywać pliki projektu.' },
}

export type ProfileChangeRequest = { projectId: string; agentId: string; profile: AccessProfile; previousSessionId: string | null }

type ProfileChange =
  | { state: 'pending'; profile: AccessProfile }
  | { state: 'error'; message?: string }

export type AiProject = {
  id: string
  name: string
  access: PanelRead<AccessProfile>
  sessionId?: string | null
  profileChange?: ProfileChange
}

export type ProjectAccessProps = {
  // Project access and change states refer to this agent only.
  agent: { id: string; name: string }
  projects: PanelList<AiProject>
  selectedProjectId: string | null
  onProjectChange: (projectId: string) => void
  onRequestProfileChange?: (request: ProfileChangeRequest) => void
}

function ProfileOptions({ confirmed, pending, onRequest }: {
  confirmed: AccessProfile
  pending: boolean
  onRequest?: (profile: AccessProfile) => void
}) {
  const group = useId()
  const [draft, setDraft] = useState(confirmed)
  if (!onRequest) return <ul aria-label="Profile dostępu" className="space-y-2 text-sm">
    {profileIds.map(profile => <li key={profile}>
      <span className="font-medium">{profiles[profile].name}</span>
      <p className="text-xs text-muted-foreground">{profiles[profile].description}</p>
    </li>)}
  </ul>

  return <div className="space-y-3">
    <fieldset disabled={pending} className="min-w-0 space-y-1.5">
      <legend className="mb-1 text-sm font-medium">Wybierz profil dostępu</legend>
      {profileIds.map(profile => {
        const id = group + profile
        const { name, description } = profiles[profile]
        return <label key={profile} className="flex gap-2 rounded-md border px-2.5 py-2 has-checked:bg-secondary/30">
          <input type="radio" name={group} value={profile} checked={draft === profile}
            aria-labelledby={id} aria-describedby={id + '-description'}
            className="mt-0.5 size-4 shrink-0 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            onChange={() => setDraft(profile)} />
          <span className="min-w-0">
            <span id={id} className="block text-sm font-medium">{name}</span>
            <span id={id + '-description'} className="block text-xs text-muted-foreground">{description}</span>
          </span>
        </label>
      })}
    </fieldset>
    <Button type="button" variant="outline" size="sm" disabled={pending || draft === confirmed}
      onClick={() => onRequest(draft)}>Zleć zmianę profilu</Button>
  </div>
}

export function ProjectAccess({ agent, projects, selectedProjectId, onProjectChange, onRequestProfileChange }: ProjectAccessProps) {
  const titleId = useId()
  const selectId = useId()
  const items = projects.state === 'ready' ? projects.value : []
  const project = items.find(item => item.id === selectedProjectId)
  const change = project?.profileChange

  return <section aria-labelledby={titleId} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={titleId} aria-level={2}>Dostęp do projektu</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {projects.state !== 'ready' ? <ReadNotice read={projects} /> : items.length === 0
          ? <PanelMessage>Brak projektów.</PanelMessage>
          : <>
            <div className="space-y-1">
              <label htmlFor={selectId} className="block text-sm font-medium">Projekt</label>
              <select id={selectId} value={project?.id ?? ''} onChange={event => onProjectChange(event.currentTarget.value)}
                className="h-9 w-full min-w-0 rounded-md border border-button-border bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring">
                <option value="" disabled>Wybierz projekt</option>
                {items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
            </div>
            {project && <>
              <p className="wrap-anywhere text-sm text-muted-foreground">Agent <span className="font-medium text-foreground">{agent.name}</span></p>
              {project.access.state === 'ready' ? <>
                <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
                  <span>Potwierdzony profil</span><Badge>{profiles[project.access.value].name}</Badge>
                </div>
                <ProfileOptions key={JSON.stringify([agent.id, project.id, project.access.value, project.sessionId])}
                  confirmed={project.access.value} pending={change?.state === 'pending'}
                  onRequest={onRequestProfileChange && (profile => onRequestProfileChange({ projectId: project.id,
                    agentId: agent.id, previousSessionId: project.sessionId ?? null, profile }))} />
              </> : <ReadNotice read={project.access} />}
              {change?.state === 'pending' &&
                <PanelMessage>Oczekiwanie na potwierdzenie profilu „{profiles[change.profile].name}”.</PanelMessage>}
              {change?.state === 'error' &&
                <PanelMessage error>{change.message ?? 'Nie udało się potwierdzić zmiany profilu.'}</PanelMessage>}
            </>}
          </>}
      </CardContent>
    </Card>
  </section>
}
