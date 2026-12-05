import { useId, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { PaperclipCap, PaperclipProject, ProjectCapChange } from '@/lib/paperclip-panel'
import { PanelMessage, ReadNotice, type PanelList } from './panel-state'
import { ProfileRadios, ProjectPicker } from './project-access'

const profiles = {
  none: { name: 'Brak dostępu', description: 'Paperclip nie ma dostępu do plików projektu.' },
  'read-only': { name: 'Tylko odczyt', description: 'Paperclip może odczytywać pliki projektu.' },
  developer: { name: 'Odczyt i zapis', description: 'Paperclip może odczytywać i zapisywać pliki projektu.' },
}

function CapOptions({ project, cap, pending, onRequest }: {
  project: PaperclipProject
  cap: PaperclipCap
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const [draft, setDraft] = useState(cap.profile)
  const retryPending = project.access.state === 'recovery_required'
  const confirmWithdrawal = draft === 'none' && cap.profile === 'none'
  const canSubmit = !pending && project.set_cap_profiles.includes(draft) &&
    (draft !== cap.profile || retryPending || confirmWithdrawal)
  return <div className="space-y-3">
    <ProfileRadios labels={profiles} selected={draft} available={project.set_cap_profiles} disabled={pending} onChange={setDraft} />
    <Button type="button" variant="outline" size="sm" disabled={!canSubmit} onClick={() => {
      if (canSubmit) onRequest({ project_id: project.project_id, profile: draft, previous_revision: cap.revision })
    }}>{confirmWithdrawal ? 'Potwierdź brak dostępu' : 'Zleć zmianę profilu'}</Button>
  </div>
}

export function PaperclipAccess({ projects, pending, onRequest }: {
  projects: PanelList<PaperclipProject>
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const title = useId()
  const [selectedId, setSelectedId] = useState('')
  const items = projects.state === 'ready' ? projects.value : []
  const project = items.find(item => item.project_id === selectedId) ?? items[0]
  return <section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={title} aria-level={2}>Dostęp do projektu</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {projects.state !== 'ready' ? <ReadNotice read={projects} /> : !project ? <PanelMessage>Brak projektów.</PanelMessage> : <>
          <ProjectPicker projects={items.map(item => ({ id: item.project_id, name: item.name }))}
            selected={project.project_id} onChange={setSelectedId} />
          <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Zapisany limit</span><Badge>{project.cap ? profiles[project.cap.profile].name : 'Stan nieznany'}</Badge>
          </div>
          {project.access.state === 'confirmed' ? <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Potwierdzony profil</span><Badge>{profiles[project.access.profile].name}</Badge>
          </div> : project.access.state === 'recovery_required' ?
            <PanelMessage error>Nie potwierdzono zakończenia sesji. Wymagane odzyskanie.</PanelMessage> :
            <PanelMessage>Stan dostępu nieznany.</PanelMessage>}
          {project.cap && project.set_cap_profiles.length > 0 &&
            <CapOptions key={JSON.stringify([project.project_id, project.cap.revision])} project={project}
              cap={project.cap} pending={pending} onRequest={onRequest} />}
        </>}
      </CardContent>
    </Card>
  </section>
}
