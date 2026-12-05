import { useId, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { browserConsentControl, type PaperclipCap, type PaperclipProject, type PaperclipSnapshot,
  type ProjectCapChange } from '@/lib/paperclip-panel'
import { PanelMessage, ReadNotice, type PanelRead } from './panel-state'
import { ProfileRadios, ProjectPicker } from './project-access'

const profiles = {
  none: { name: 'Brak dostępu', description: 'Paperclip nie ma dostępu do plików projektu.' },
  'read-only': { name: 'Tylko odczyt', description: 'Paperclip może odczytywać pliki projektu.' },
  developer: { name: 'Odczyt i zapis', description: 'Paperclip może odczytywać i zapisywać pliki projektu.' },
}
const browserUsage = { active: 'Aktywne', inactive: 'Nieaktywne', unknown: 'Stan nieznany' }

function CapOptions({ project, cap, browser, pending, onRequest }: {
  project: PaperclipProject
  cap: PaperclipCap
  browser: ReturnType<typeof browserConsentControl>
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const browserHelp = useId()
  const [draft, setDraft] = useState(cap.profile)
  const [browserDraft, setBrowserDraft] = useState(browser?.consent === 'on')
  const retryPending = project.access.state === 'recovery_required'
  const confirmWithdrawal = draft === 'none' && cap.profile === 'none'
  const requested = browserDraft ? 'on' : 'off'
  const showBrowser = browser && draft === 'developer'
  const saveBrowser = showBrowser && browser.action === requested && (requested !== browser.consent || retryPending)
  const saveProfile = project.set_cap_profiles.includes(draft) &&
    (draft !== cap.profile || retryPending || confirmWithdrawal)
  const canSubmit = !pending && (saveBrowser || saveProfile)
  return <div className="space-y-3">
    {project.set_cap_profiles.length > 0 &&
      <ProfileRadios labels={profiles} selected={draft} available={project.set_cap_profiles} disabled={pending} onChange={profile => {
        setDraft(profile)
        setBrowserDraft(browser?.consent === 'on')
      }} />}
    {showBrowser && <fieldset disabled={pending} className="min-w-0 space-y-2 text-sm">
      <legend className="mb-1 font-medium">Zarządzana przeglądarka</legend>
      <div role="status" className="flex flex-wrap items-center gap-2">
        <span>Zapisana zgoda</span><Badge>{browser.consent === 'on' ? 'Włączona' : 'Wyłączona'}</Badge>
      </div>
      <div role="status" className="flex flex-wrap items-center gap-2">
        <span>Zaobserwowane użycie</span><Badge>{browserUsage[browser.effective]}</Badge>
      </div>
      <label className="flex items-center gap-2">
        <input type="checkbox" className="size-4 shrink-0 accent-primary" checked={browserDraft} aria-describedby={browserHelp}
          onChange={event => setBrowserDraft(event.currentTarget.checked)} />
        Zezwól na zarządzaną przeglądarkę
      </label>
      <p id={browserHelp} className="text-xs text-muted-foreground">Zgoda pozwala zadaniu Paperclip otworzyć ustaloną stronę tego projektu.</p>
    </fieldset>}
    <Button type="button" variant="outline" size="sm" disabled={!canSubmit} onClick={() => {
      if (!canSubmit) return
      const target = { project_id: project.project_id, previous_revision: cap.revision }
      if (saveBrowser) onRequest({ ...target, profile: 'developer', services: browserDraft ? ['browser'] : [] })
      else onRequest({ ...target, profile: draft })
    }}>{saveBrowser ? browserDraft ? 'Zapisz zgodę na przeglądarkę' : 'Cofnij zgodę na przeglądarkę' :
      confirmWithdrawal ? 'Potwierdź brak dostępu' : 'Zleć zmianę profilu'}</Button>
  </div>
}

export function PaperclipAccess({ state, pending, onRequest }: {
  state: PanelRead<PaperclipSnapshot>
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const title = useId()
  const [selectedId, setSelectedId] = useState('')
  const items = state.state === 'ready' ? state.value.projects : []
  const project = items.find(item => item.project_id === selectedId) ?? items[0]
  const browser = state.state === 'ready' && project ? browserConsentControl(project, state.value.integration) : undefined
  return <section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={title} aria-level={2}>Dostęp do projektu</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {state.state !== 'ready' ? <ReadNotice read={state} /> : !project ? <PanelMessage>Brak projektów.</PanelMessage> : <>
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
          {project.cap && (project.set_cap_profiles.length > 0 || browser) &&
            <CapOptions key={JSON.stringify([project.project_id, project.cap.revision, browser?.action, browser?.consent])}
              project={project} cap={project.cap} browser={browser} pending={pending} onRequest={onRequest} />}
        </>}
      </CardContent>
    </Card>
  </section>
}
