import { useId, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { PanelMessage, ReadNotice, type PanelList, type PanelRead } from './panel-state'

const profileIds = ['none', 'read-only', 'developer'] as const

export type AccessProfile = typeof profileIds[number]

const serviceIds = ['dependencies', 'browser', 'private_mail'] as const
export type DeveloperService = typeof serviceIds[number]
export type ManagedAgent = { id: string; name: string }

const serviceLabels: Record<DeveloperService, string> = {
  dependencies: 'Pobieranie publicznych zależności',
  browser: 'Zarządzana przeglądarka',
  private_mail: 'Prywatna poczta testowa',
}

const profiles: Record<AccessProfile, { name: string; description: string }> = {
  none: { name: 'Brak dostępu', description: 'Agent nie ma dostępu do plików projektu.' },
  'read-only': { name: 'Tylko odczyt', description: 'Agent może odczytywać pliki projektu.' },
  developer: { name: 'Deweloper', description: 'Agent może odczytywać i zapisywać pliki projektu.' },
}

export type ProfileChangeRequest = { projectId: string; agentId: string; profile: AccessProfile;
  previousSessionId: string | null; services?: DeveloperService[] }

type ProfileChange =
  | { state: 'pending'; profile: AccessProfile }
  | { state: 'error'; message?: string }

export type AiProject = {
  id: string
  name: string
  access: PanelRead<AccessProfile>
  sessionId?: string | null
  services?: DeveloperService[]
  developerAvailable: boolean
  availableServices: DeveloperService[]
  profileChange?: ProfileChange
}

export type ProjectAccessProps = {
  // Project access and change states refer to this agent only.
  agents: ManagedAgent[]
  selectedAgentId: string | null
  onAgentChange: (agentId: string) => void
  projects: PanelList<AiProject>
  selectedProjectId: string | null
  onProjectChange: (projectId: string) => void
  onRequestProfileChange?: (request: ProfileChangeRequest) => void
}

function ProfileOptions({ confirmed, services, developerAvailable, availableServices, pending, onRequest }: {
  confirmed: AccessProfile
  services?: DeveloperService[]
  developerAvailable: boolean
  availableServices: DeveloperService[]
  pending: boolean
  onRequest?: (profile: AccessProfile, services?: DeveloperService[]) => void
}) {
  const [draft, setDraft] = useState(confirmed)
  const [selection, setSelection] = useState<DeveloperService[]>(confirmed === 'developer' ? services ?? [] : [...serviceIds])
  const selectedServices = availableServices.filter(service => selection.includes(service))
  const serviceChanged = draft === 'developer' && serviceIds.some(service =>
    selectedServices.includes(service) !== (services?.includes(service) ?? false))
  if (!onRequest) return <ul aria-label="Profile dostępu" className="space-y-2 text-sm">
    {profileIds.map(profile => <li key={profile}>
      <span className="font-medium">{profiles[profile].name}</span>
      <p className="text-xs text-muted-foreground">{profiles[profile].description}</p>
    </li>)}
  </ul>

  return <div className="space-y-3">
    <ProfileRadios labels={profiles} selected={draft} onChange={setDraft} disabled={pending}
      available={developerAvailable ? profileIds : ['none', 'read-only']} />
    {!developerAvailable && <p role="status" className="text-sm text-muted-foreground">
      Uruchamianie sesji Deweloper jest niedostępne. Sprawdź publikację DevStack Tools.
    </p>}
    {draft === 'developer' && <fieldset disabled={pending || !developerAvailable} className="space-y-1.5 text-sm">
      <legend className="mb-1 font-medium">Dodatkowe uprawnienia</legend>
      {serviceIds.map(service => {
        const available = availableServices.includes(service)
        const granted = services?.includes(service) ?? false
        return <label key={service} className="flex items-center gap-2">
          <input type="checkbox" className="accent-primary" disabled={!available} checked={available ? selectedServices.includes(service) : granted}
            onChange={event => setSelection(event.currentTarget.checked ? [...selection, service] : selection.filter(id => id !== service))} />
          {serviceLabels[service]}{!available && (granted ? ' (przyznana, obecnie niedostępna)' : ' (niedostępna)')}
        </label>
      })}
      {services?.some(service => !availableServices.includes(service)) &&
        <p className="text-xs text-muted-foreground">Nowy przydział obejmie tylko dostępne usługi.</p>}
      <p className="text-xs text-muted-foreground">Niedostępne: uwierzytelniony odczyt GitHub, zapis GitHub i zewnętrzne API.</p>
    </fieldset>}
    <Button type="button" variant="outline" size="sm"
      disabled={pending || (draft === 'developer' && !developerAvailable) || (draft === confirmed && !serviceChanged)}
      onClick={() => onRequest(draft, draft === 'developer' ? selectedServices : undefined)}>Zleć zmianę profilu</Button>
  </div>
}

export function ProfileRadios({ labels, selected, available, disabled, onChange }: {
  labels: typeof profiles
  selected: AccessProfile
  available: readonly AccessProfile[]
  disabled: boolean
  onChange: (profile: AccessProfile) => void
}) {
  const group = useId()
  return <fieldset disabled={disabled} className="min-w-0 space-y-1.5">
    <legend className="mb-1 text-sm font-medium">Wybierz profil dostępu</legend>
    {profileIds.map(profile => {
      const id = group + profile
      const { name, description } = labels[profile]
      return <label key={profile} className="flex gap-2 rounded-md border px-2.5 py-2 has-checked:bg-secondary/30">
        <input type="radio" name={group} value={profile} checked={selected === profile}
          disabled={!available.includes(profile)} aria-labelledby={id} aria-describedby={id + '-description'}
          className="mt-0.5 size-4 shrink-0 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          onChange={() => onChange(profile)} />
        <span className="min-w-0">
          <span id={id} className="block text-sm font-medium">{name}</span>
          <span id={id + '-description'} className="block text-xs text-muted-foreground">{description}</span>
        </span>
      </label>
    })}
  </fieldset>
}

export function ProjectPicker({ projects, selected, onChange }: {
  projects: readonly { id: string; name: string }[]
  selected: string
  onChange: (id: string) => void
}) {
  const id = useId()
  return <div className="space-y-1">
    <label htmlFor={id} className="block text-sm font-medium">Projekt</label>
    <select id={id} value={selected} onChange={event => onChange(event.currentTarget.value)}
      className="h-9 w-full min-w-0 rounded-md border border-button-border bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <option value="" disabled>Wybierz projekt</option>
      {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
    </select>
  </div>
}

export function ProjectAccess({ agents, selectedAgentId, onAgentChange, projects, selectedProjectId,
  onProjectChange, onRequestProfileChange }: ProjectAccessProps) {
  const titleId = useId()
  const agentId = useId()
  const agent = agents.find(item => item.id === selectedAgentId)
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
              <label htmlFor={agentId} className="block text-sm font-medium">Agent</label>
              <select id={agentId} value={agent?.id ?? ''} onChange={event => onAgentChange(event.currentTarget.value)}
                className="h-9 w-full min-w-0 rounded-md border border-button-border bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring">
                <option value="" disabled>Wybierz agenta</option>
                {agents.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
            </div>
            <ProjectPicker projects={items} selected={project?.id ?? ''} onChange={onProjectChange} />
            {project && agent && <>
              {project.access.state === 'ready' ? <>
                <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
                  <span>Potwierdzony profil</span><Badge>{profiles[project.access.value].name}</Badge>
                </div>
                <ProfileOptions key={JSON.stringify([agent.id, project.id, project.access.value, project.sessionId, project.services])}
                  confirmed={project.access.value} services={project.services} developerAvailable={project.developerAvailable}
                  availableServices={project.availableServices}
                  pending={change?.state === 'pending'}
                  onRequest={onRequestProfileChange && ((profile, services) => onRequestProfileChange({ projectId: project.id,
                    agentId: agent.id, previousSessionId: project.sessionId ?? null, profile, services }))} />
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
