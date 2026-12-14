import { useId, useLayoutEffect, useRef, useState } from 'react'
import { AlertDialog } from '@base-ui/react/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { nativeGrantChange, paperclipServices, paperclipServiceState, type PaperclipService, type PaperclipCap, type PaperclipProject, type PaperclipSnapshot,
  type ProjectCapChange } from '@/lib/paperclip-panel'
import { PanelMessage, ReadNotice, type PanelRead } from './panel-state'
import { ProfileRadios, ProjectPicker } from './project-access'

const profiles = {
  none: { name: 'Brak dostępu', description: 'Paperclip nie ma dostępu do plików projektu.' },
  'read-only': { name: 'Tylko odczyt', description: 'Paperclip może odczytywać pliki projektu.' },
  developer: { name: 'Odczyt i zapis', description: 'Paperclip może odczytywać i zapisywać pliki projektu.' },
}
const usage = { active: 'Aktywne', inactive: 'Nieaktywne', unknown: 'Stan nieznany' }
const serviceLabels = {
  browser: {
    name: 'Zarządzana przeglądarka',
    allow: 'Zezwól na zarządzaną przeglądarkę',
    save: 'Zapisz zgodę na przeglądarkę',
    withdraw: 'Cofnij zgodę na przeglądarkę',
    description: 'Zgoda pozwala zadaniu Paperclip otworzyć ustaloną stronę tego projektu.',
  },
  dependencies: {
    name: 'Publiczne zależności projektu',
    allow: 'Zezwól na pobieranie zależności',
    save: 'Zapisz zgodę na zależności',
    withdraw: 'Cofnij zgodę na zależności',
    description: 'Zezwala na pobieranie publicznych pakietów Composer i npm z dozwolonych źródeł. Wymaga DevStack Tools.',
  },
  mariadb: {
    name: 'MariaDB projektu',
    allow: 'Zezwól na dostęp do MariaDB projektu',
    save: 'Zapisz zgodę na MariaDB',
    withdraw: 'Cofnij zgodę na MariaDB',
    description: 'Po aktywacji przydziału zadania Paperclip mogą zmieniać dane i wykonywać migracje. Zatrzymanie nie cofa zatwierdzonych zmian.',
  },
  private_mail: {
    name: 'Prywatna skrzynka testowa',
    allow: 'Zezwól na prywatną skrzynkę testową',
    save: 'Zapisz zgodę na prywatną skrzynkę testową',
    withdraw: 'Cofnij zgodę na prywatną skrzynkę testową',
    description: 'Zgoda pozwala ustalonemu zadaniu Paperclip sprawdzić wiadomość testową w lokalnej skrzynce Mailpit.',
  },
}

function ServiceConsent({ service, state, pending, onSave, native }: {
  native: boolean
  service: PaperclipService
  state: NonNullable<ReturnType<typeof paperclipServiceState>>
  pending: boolean
  onSave: (selection: readonly PaperclipService[]) => void
}) {
  const help = useId()
  const labels = serviceLabels[service]
  const description = native && service === 'browser' ?
    'Pozwala testować stronę projektu w osobnej przeglądarce sesji, także wypełniać i wysyłać formularze.' :
    native && service === 'private_mail' ?
      'Udostępnia prywatny Mailpit tylko w tej sesji. Wiadomości znikają po jej zakończeniu.' : labels.description
  const [checked, setChecked] = useState(state.consent === 'on')
  const { action, selection } = state
  const canSubmit = !pending && action === (checked ? 'on' : 'off')
  return <fieldset disabled={pending} className="min-w-0 space-y-2 text-sm">
    <legend className="mb-1 font-medium">{labels.name}</legend>
    <div role="status" className="flex flex-wrap items-center gap-2">
      <span>Zapisana zgoda</span><Badge>{state.consent === 'on' ? 'Włączona' : 'Wyłączona'}</Badge>
    </div>
    <div role="status" className="flex flex-wrap items-center gap-2">
      <span>Zaobserwowane użycie</span><Badge>{usage[state.effective]}</Badge>
    </div>
    <div role="status" className="flex flex-wrap items-center gap-2">
      <span>Dostępność</span><Badge>{state.supported === null ? 'Stan nieznany' : state.supported ? 'Obsługiwana' : 'Niedostępna'}</Badge>
    </div>
    {action && <label className="flex items-center gap-2">
      <input type="checkbox" className="size-4 shrink-0 accent-primary" checked={checked} aria-describedby={help}
        onChange={event => setChecked(event.currentTarget.checked)} />
      {labels.allow}
    </label>}
    <p id={help} className="text-xs text-muted-foreground">{description}</p>
    {action && selection && <Button type="button" variant="outline" size="sm"
      className="h-auto min-h-8 max-w-full whitespace-normal py-1" disabled={!canSubmit} onClick={() => {
      if (canSubmit) onSave(selection)
    }}>{checked ? labels.save : labels.withdraw}</Button>}
  </fieldset>
}

function CapOptions({ project, cap, integration, pending, onRequest }: {
  project: PaperclipProject
  cap: PaperclipCap
  integration: PaperclipSnapshot['integration']
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const [draft, setDraft] = useState(cap.profile)
  const confirmWithdrawal = draft === 'none' && cap.profile === 'none'
  const target = { project_id: project.project_id, previous_revision: cap.revision }
  const canSubmit = !pending && project.set_cap_profiles.includes(draft) &&
    (draft !== cap.profile || project.access.state === 'recovery_required' || confirmWithdrawal)
  return <div className="space-y-3">
    {project.set_cap_profiles.length > 0 && <>
      <ProfileRadios labels={profiles} selected={draft} available={project.set_cap_profiles} disabled={pending} onChange={setDraft} />
      <Button type="button" variant="outline" size="sm" disabled={!canSubmit} onClick={() => {
        if (canSubmit) onRequest({ ...target, profile: draft })
      }}>{confirmWithdrawal ? 'Potwierdź brak dostępu' : 'Zleć zmianę profilu'}</Button>
    </>}
    {draft === 'developer' && paperclipServices.map(service => {
      const state = paperclipServiceState(project, integration, service)
      return state && <ServiceConsent native={project.native_workspace === true} key={JSON.stringify([service, state.action, state.consent])} service={service}
        state={state} pending={pending} onSave={services => onRequest({ ...target, profile: 'developer', services })} />
    })}
  </div>
}

export function PaperclipAccess({ state, pending, onRequest }: {
  state: PanelRead<PaperclipSnapshot>
  pending: boolean
  onRequest: (change: ProjectCapChange) => void
}) {
  const title = useId()
  const [selectedId, setSelectedId] = useState('')
  const [grantSelection, setGrantSelection] = useState<ProjectCapChange | null>(null)
  const cancelGrant = useRef<HTMLButtonElement>(null)
  const items = state.state === 'ready' ? state.value.projects : []
  const project = items.find(item => item.project_id === selectedId) ?? items[0]
  const activation = state.state === 'ready' && project && nativeGrantChange(state.value, project)
  const confirmedTarget = activation && grantSelection &&
    grantSelection.project_id === activation.project_id && grantSelection.profile === activation.profile &&
    grantSelection.previous_revision === activation.previous_revision &&
    grantSelection.activation_revision === activation.activation_revision ? activation : null
  useLayoutEffect(() => {
    if (grantSelection && !confirmedTarget) setGrantSelection(null)
  }, [grantSelection, confirmedTarget])
  return <section aria-labelledby={title} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={title} aria-level={2}>Dostęp do projektu</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {state.state !== 'ready' ? <ReadNotice read={state} /> : !project ? <PanelMessage>Brak projektów.</PanelMessage> : <>
          <ProjectPicker projects={items.map(item => ({ id: item.project_id, name: item.name }))}
            selected={project.project_id} onChange={setSelectedId} />
          {project.paperclip_company_id && <p className="break-all text-sm">Organizacja Paperclip {project.paperclip_company_id}</p>}
          <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Zapisany limit</span><Badge>{project.cap ? profiles[project.cap.profile].name : 'Stan nieznany'}</Badge>
          </div>
          {project.access.state === 'confirmed' ? <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <span>Potwierdzony profil</span><Badge>{profiles[project.access.profile].name}</Badge>
          </div> : project.access.state === 'recovery_required' ?
            <PanelMessage error>Nie potwierdzono zakończenia sesji. Wymagane odzyskanie.</PanelMessage> :
            <PanelMessage>Stan dostępu nieznany.</PanelMessage>}
          {project.mariadb != null && <PanelMessage>
            Pełny katalog projektu obejmuje plik .env także przy samym odczycie. Dostęp do MariaDB wymaga uprawnienia „Odczyt i zapis” oraz osobnej zgody.
          </PanelMessage>}
          {project.native_grant === 'authorized' && <PanelMessage>Przydział lokalny: aktywny.</PanelMessage>}
          {activation && <Button type="button" variant="outline" size="sm" disabled={pending}
            onClick={() => setGrantSelection(activation)}>Aktywuj przydział Paperclip</Button>}
          <AlertDialog.Root open={!!confirmedTarget} onOpenChange={open => { if (!open) setGrantSelection(null) }}>
            <AlertDialog.Portal>
              <AlertDialog.Backdrop className="fixed inset-0 z-50 bg-black/50" />
              <AlertDialog.Popup initialFocus={cancelGrant}
                className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-3 rounded-xl border bg-card p-4 shadow-xl">
                <AlertDialog.Title className="font-semibold">Aktywować przydział dla {project.name}?</AlertDialog.Title>
                <AlertDialog.Description className="text-sm text-muted-foreground">
                  {project.paperclip_company_id && <span className="block break-all">Organizacja Paperclip {project.paperclip_company_id}</span>}
                  Przydział udostępnia Paperclip wyłącznie wskazany projekt w granicach zapisanego dostępu.
                  Nie uruchamia zadania ani dodatkowych usług. Po restarcie środowiska może wymagać ponownej aktywacji.
                </AlertDialog.Description>
                <div className="flex flex-wrap justify-end gap-2">
                  <AlertDialog.Close render={<Button ref={cancelGrant} type="button" variant="outline" />}>Anuluj</AlertDialog.Close>
                  <Button type="button" disabled={pending || !confirmedTarget} onClick={() => {
                    if (!confirmedTarget) return
                    setGrantSelection(null)
                    onRequest(confirmedTarget)
                  }}>Potwierdź przydział</Button>
                </div>
              </AlertDialog.Popup>
            </AlertDialog.Portal>
          </AlertDialog.Root>
          {project.cap &&
            <CapOptions key={JSON.stringify([project.project_id, project.cap.revision])}
              project={project} cap={project.cap} integration={state.value.integration} pending={pending} onRequest={onRequest} />}
        </>}
      </CardContent>
    </Card>
  </section>
}
