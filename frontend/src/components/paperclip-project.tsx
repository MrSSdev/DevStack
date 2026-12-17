import { useEffect, useLayoutEffect, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { request, runOperation } from '@/lib/api'
import { paperclipPanelUrl, paperclipServices, paperclipSessionAccess, type PaperclipService } from '@/lib/paperclip-panel'

const endpoint = '/api/paperclip/admin/projects'
const projectRefreshMs = 20000
const names = {
  dependencies: 'Publiczne zależności · Composer i npm',
  browser: 'Testy przeglądarkowe · Chromium i Playwright',
  private_mail: 'Prywatna poczta testowa sesji',
  mariadb: 'MariaDB projektu',
}
const messages: Record<string, string> = {
  loading: 'Sprawdzanie połączenia…', ready: 'Połączono z Paperclip', denied: 'Brak uprawnień w Paperclip',
  connect: 'Połącz konto właściciela Paperclip', disabled: 'Brak aktywnej integracji wykonawczej',
  offline: 'Brak połączenia z Paperclip', missing: 'Projekt lub organizacja są niedostępne',
  stale: 'Dane uległy zmianie. Odśwież listę.', login: 'Wymagane logowanie hasłem administratora',
}
type Entry = { id: string; name: string; revision: string }
type Profile = 'developer' | 'read-only'
type Snapshot = {
  state: string; project_id?: string; revision?: string; gate?: string; eligible?: boolean
  company?: string; remote?: string; selected?: string; companies?: (Entry & { prefix: string })[]; projects?: Entry[]
  supported?: PaperclipService[]; grant?: 'unknown' | 'inactive' | 'authorized'
  recovery?: { profile: Profile; services: PaperclipService[] }
  cap?: { profile: Profile | 'none'; services: PaperclipService[]; draining: boolean }
}
type Draft = { company: string; mode: 'create' | 'link'; remote: string; profile: Profile; services: PaperclipService[] }
const empty: Draft = { company: '', mode: 'create', remote: '', profile: 'read-only', services: [] }
const selectStyle = 'block w-full min-w-0 rounded-md border bg-background px-2 py-2 text-sm'
const loading = { state: 'loading' }

export function useSharing(active: boolean, slug?: string, database = true, creating = false) {
  const [snapshot, setSnapshot] = useState<Snapshot>(loading)
  const [grantExpired, setGrantExpired] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [draft, setDraft] = useState(empty)
  const [editing, setEditing] = useState(false)
  const [enabled, setEnabled] = useState(false)
  const [pending, setPending] = useState(false)
  const [approval, setApproval] = useState('')
  const [error, setError] = useState('')
  const [list, setList] = useState<Snapshot>()
  const reload = () => {
    if (slug && snapshot.remote) setDraft(empty)
    setRefresh(value => value + 1)
  }
  const edit = (replace: boolean) => {
    const cap = snapshot.recovery ?? snapshot.cap
    setDraft(replace || !snapshot.remote ? empty : {
      company: snapshot.company!, mode: 'link', remote: snapshot.remote,
      profile: cap?.profile === 'developer' ? 'developer' : 'read-only', services: cap?.services ?? [],
    })
    setEditing(true)
  }
  useEffect(() => {
    setEnabled(false); setApproval(''); setError(''); setDraft(empty); setEditing(false)
  }, [slug, creating])
  useLayoutEffect(() => {
    setEditing(false); setSnapshot(loading)
    if (!active || (slug && document.hidden)) return
    const controller = new AbortController()
    const deadline = window.setTimeout(() => {
      controller.abort()
      setSnapshot({ state: 'offline' })
    }, 12000)
    function cancel() {
      window.clearTimeout(deadline)
      controller.abort()
    }
    if (slug) document.addEventListener('visibilitychange', cancel)
    void request<Snapshot>('GET', endpoint + (slug ? '?slug=' + encodeURIComponent(slug) : ''), undefined, undefined, controller.signal)
      .then(reply => {
        if (controller.signal.aborted) return
        setGrantExpired(false)
        setSnapshot(reply)
      })
      .catch(reason => {
        if (!controller.signal.aborted) setSnapshot({ state: /hasłem/.test(String(reason)) ? 'login' : 'offline' })
      })
      .finally(() => window.clearTimeout(deadline))
    return () => {
      document.removeEventListener('visibilitychange', cancel)
      cancel()
    }
  }, [slug, active, refresh])
  useEffect(() => {
    // Editing a draft must not extend the lifetime of a positive reading.
    if (!active || !slug || !snapshot.grant) return
    const timer = window.setTimeout(() => setGrantExpired(true), projectRefreshMs)
    return () => window.clearTimeout(timer)
  }, [slug, active, snapshot])
  useEffect(() => {
    if (!slug || !active) return
    // The permit can disappear or be reissued without a configuration change.
    // Keep an open draft intact, but never keep its old grant indication.
    function observe() {
      setGrantExpired(true)
      if (!document.hidden && !editing && !pending && !approval && !draft.company) setRefresh(value => value + 1)
    }
    document.addEventListener('visibilitychange', observe)
    const timer = window.setInterval(observe, projectRefreshMs)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', observe)
    }
  }, [slug, active, editing, pending, approval, draft.company])

  // A deleted target leaves its company selected in the initial response.
  // Fetch that company's directory explicitly before approving a replacement.
  const reuseDirectory = draft.company === snapshot.selected && snapshot.state === 'ready'
  useEffect(() => {
    setList(undefined)
    if (!active || !draft.company || reuseDirectory || snapshot.state === 'loading') return
    const controller = new AbortController()
    const params = new URLSearchParams({ company: draft.company, ...(slug ? { slug } : {}) })
    void request<Snapshot>('GET', endpoint + '?' + params, undefined, undefined, controller.signal)
      .then(reply => { if (!controller.signal.aborted) setList(reply) })
      .catch(() => { if (!controller.signal.aborted) setList({ state: 'offline' }) })
    return () => controller.abort()
  }, [active, draft.company, slug, snapshot, reuseDirectory])

  const source = reuseDirectory ? snapshot : list
  const company = snapshot.companies?.find(item => item.id === draft.company)
  const projects = source?.selected === draft.company ? source?.projects : undefined
  const remote = projects?.find(item => item.id === draft.remote)
  const allowed = (service: PaperclipService) => snapshot.supported?.includes(service) && (service !== 'mariadb' || database)
  const services = paperclipServices.filter(service => draft.profile === 'developer' && draft.services.includes(service) && allowed(service))
  const emptyDirectory = snapshot.state === 'ready' && snapshot.companies?.length === 0 && !snapshot.remote
  useEffect(() => {
    if (!active || !emptyDirectory || slug) return
    const refreshDirectory = () => {
      if (!document.hidden) setRefresh(value => value + 1)
    }
    document.addEventListener('visibilitychange', refreshDirectory)
    return () => document.removeEventListener('visibilitychange', refreshDirectory)
  }, [active, emptyDirectory, slug])
  const available = !emptyDirectory && ['ready', 'missing'].includes(snapshot.state) && snapshot.gate === 'open' && snapshot.eligible === true
  const choice = available && company && source?.revision === snapshot.revision && source?.state === 'ready' &&
    source.selected === draft.company && (draft.mode === 'create' || remote) && snapshot.revision ? {
      company: company.id, company_revision: company.revision, revision: snapshot.revision,
      remote: draft.mode === 'link' ? remote!.id : null, remote_revision: draft.mode === 'link' ? remote!.revision : null,
      profile: draft.profile, services,
    } : undefined

  async function send(csrf: string, action: 'connect' | 'confirm' | 'share' | 'revoke' | 'unlink') {
    if (pending || (action === 'share' && !choice)) return
    const data = action === 'connect' || action === 'confirm' ? { action } :
      { action, project_id: snapshot.project_id, ...(action === 'share' ? { choice } : { revision: snapshot.revision }) }
    setPending(true); setError('')
    try {
      const result = await runOperation<{ state: string; path?: string }>(endpoint, csrf, data, {
        title: action === 'share' ? 'Udostępnianie projektu' : action === 'revoke' ? 'Cofanie dostępu' :
          action === 'unlink' ? 'Usuwanie powiązania' : 'Łączenie z Paperclip',
        onError: reason => setError(String(reason instanceof Error ? reason.message : reason)),
      })
      if (result?.state === 'approval' && result.path?.startsWith('/cli-auth/')) setApproval(result.path)
      else if (action !== 'confirm' || result) {
        setApproval(''); if (result) setDraft(empty); reload()
      }
    } finally { setPending(false) }
  }
  const view: Snapshot = grantExpired && slug ? { ...snapshot, grant: 'unknown' } : snapshot
  return { snapshot: view, available, emptyDirectory, company, remote, services, allowed, choice, source, projects, draft, setDraft, enabled,
    setEnabled, editing, edit, pending, send, approval, error, reload }
}
type Sharing = ReturnType<typeof useSharing>

export function SharingPreview({ sharing: s, name }: { sharing: Sharing; name: string }) {
  if (!s.enabled) return null
  return <div className="space-y-1 border-t pt-3 text-sm wrap-anywhere">
    <strong>Paperclip</strong>
    <p>{s.company?.name || 'Wybierz organizację'} · {s.draft.mode === 'create' ? (name || 'Nowy projekt') : s.remote?.name || 'Wybierz projekt'}</p>
    <p>{paperclipSessionAccess(s.draft.profile)}</p>
    <p className="text-xs text-muted-foreground">{s.services.map(service => names[service]).join(', ') || 'Bez dodatkowych usług'}</p>
  </div>
}

export function SharingForm({ sharing: s, csrf, name, create = false, eligible = true, emergency = false }: {
  sharing: Sharing; csrf: string; name: string; create?: boolean; eligible?: boolean; emergency?: boolean
}) {
  const { snapshot: view, draft, setDraft } = s
  const [confirmation, setConfirmation] = useState<{ action: 'unlink' | 'revoke'; revision?: string }>()
  const confirm = confirmation?.revision === view.revision ? confirmation?.action : undefined
  const setConfirm = (action?: 'unlink' | 'revoke') => setConfirmation(action ? { action, revision: view.revision } : undefined)
  const linked = Boolean(view.remote)
  const boundCompany = view.companies?.find(row => row.id === view.company)
  const boundProject = view.projects?.find(row => row.id === view.remote)
  const state = view.cap?.draining ? 'Zmiana oczekuje na dokończenie' : view.gate !== 'open' ? 'Lokalna blokada' :
    view.grant === 'authorized' ? 'Aktywny przydział' : view.grant === 'inactive' ? 'Brak przydziału' : 'Przydział niepotwierdzony'
  const warning = !eligible || view.eligible === false ? 'Wymagany jest gotowy projekt Laravel z izolowanym HTTPS.' :
    view.gate && view.gate !== 'open' ? 'Aby aktywować dostęp, zdejmij blokadę w zakładce Paperclip.' : ''
  const form = create ? s.enabled : s.editing || !linked
  if (emergency && !linked) return null
  return <div className="grid min-w-0 gap-3 text-sm wrap-anywhere">
    {!emergency && <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <span role="status" className="text-xs text-muted-foreground">{messages[view.state] ?? 'Stan niepotwierdzony'}</span>
        <Button type="button" size="icon" variant="ghost" aria-label="Odśwież Paperclip" disabled={s.pending} onClick={s.reload}><RefreshCw /></Button>
      </div>
      {create && <label className="flex items-center gap-2">Udostępnij w Paperclip
        <Switch aria-label="Udostępnij w Paperclip" checked={s.enabled} disabled={!s.enabled && (!s.available || !eligible)}
          onCheckedChange={value => { s.setEnabled(value); setDraft(empty) }} /></label>}
    </div>}
    {s.emptyDirectory && !emergency && <div className="grid gap-1">
      <p>W Paperclip nie ma jeszcze dostępnych organizacji. Utwórz organizację i odśwież listę.</p>
      <a className="inline-flex items-center gap-1 py-1 underline" target="_blank" rel="noreferrer"
        href={paperclipPanelUrl + 'onboarding'}><ExternalLink className="size-4" />Utwórz organizację w Paperclip</a>
    </div>}
    {view.recovery && <p role="status">Poprzedni zapis przerwano. Sprawdź oczekujące ustawienia i zatwierdź je ponownie.</p>}
    {!emergency && warning && <p className="text-xs text-muted-foreground">{warning}</p>}
    {!emergency && ['connect', 'denied'].includes(view.state) && <div className="flex flex-wrap items-center gap-2">
      {s.approval && <><a className="underline" target="_blank" rel="noreferrer" href={paperclipPanelUrl + s.approval.slice(1)}>Zatwierdź w Paperclip</a>
        <Button type="button" disabled={s.pending} onClick={() => void s.send(csrf, 'confirm')}>Potwierdź połączenie</Button></>}
      <Button type="button" variant="outline" disabled={s.pending} onClick={() => void s.send(csrf, 'connect')}>{s.approval ? 'Ponów' : 'Połącz Paperclip'}</Button>
    </div>}
    {linked && <div className="space-y-1">
      <p className="font-medium">{boundCompany?.name || 'Organizacja niepotwierdzona'} · {boundProject?.name || 'Projekt niepotwierdzony'}</p>
      <p>{view.cap?.profile === 'none' ? 'Bez dostępu' : paperclipSessionAccess(view.cap?.profile)} · {state}</p>
      <p className="text-xs text-muted-foreground">{view.cap?.services.map(service => names[service]).join(', ') || 'Bez dodatkowych usług'}</p>
      {boundProject && boundCompany && <a className="inline-flex items-center gap-1 py-1 underline" target="_blank" rel="noreferrer"
        href={paperclipPanelUrl + encodeURIComponent(boundCompany.prefix) + '/projects/' + boundProject.id}><ExternalLink className="size-4" />Otwórz projekt w Paperclip</a>}
    </div>}
    {linked && (emergency || !s.editing) && <div className="flex flex-wrap items-center gap-2">
      {!emergency && s.available && <>
        {boundProject && <Button type="button" variant="outline" disabled={s.pending} onClick={() => s.edit(false)}>{view.recovery ? 'Dokończ zmianę dostępu' : 'Ustaw dostęp i usługi'}</Button>}
        <Button type="button" variant="outline" disabled={s.pending} onClick={() => s.edit(true)}>Zmień powiązanie</Button>
      </>}
      <Button type="button" variant="outline" disabled={s.pending} onClick={() => setConfirm('revoke')}>Cofnij dostęp</Button>
      <Button type="button" variant="ghost" disabled={s.pending} onClick={() => setConfirm('unlink')}>Usuń powiązanie</Button>
    </div>}
    {confirm && linked && (emergency || !s.editing) && <div className="space-y-2 rounded-md bg-secondary p-3">
      <p>Zatrzymasz sesje tego projektu i cofniesz dostęp{confirm === 'unlink' ? ' oraz usuniesz powiązanie' : ''}. Dane w obu projektach pozostaną.</p>
      <Button type="button" variant="destructive" disabled={s.pending} onClick={() => { void s.send(csrf, confirm); setConfirm(undefined) }}>Potwierdź</Button>
      <Button type="button" variant="ghost" onClick={() => setConfirm(undefined)}>Anuluj</Button>
    </div>}
    {form && s.available && eligible && !emergency && <fieldset disabled={s.pending} className="grid min-w-0 gap-3">
      <label className="grid min-w-0 gap-1">Organizacja
        <select className={selectStyle} value={draft.company} onChange={event => setDraft({ ...empty, company: event.target.value })}>
          <option value="">{view.companies?.length ? 'Wybierz organizację' : 'Brak dostępnych organizacji'}</option>
          {view.companies?.map(row => <option key={row.id} value={row.id}>{row.name} · {row.prefix}</option>)}
        </select>
      </label>
      <label className="grid min-w-0 gap-1">Projekt Paperclip
        <select className={selectStyle} value={draft.mode} onChange={event => setDraft({ ...empty, company: draft.company, mode: event.target.value as Draft['mode'] })}>
          <option value="create">Utwórz nowy projekt{ name.trim() && ' · ' + name.trim() }</option>
          <option value="link">Powiąż istniejący projekt</option>
        </select>
      </label>
      {draft.mode === 'link' && <select aria-label="Istniejący projekt Paperclip" className={selectStyle} value={draft.remote}
        onChange={event => setDraft({ ...empty, company: draft.company, mode: 'link', remote: event.target.value })}>
        <option value="">{!draft.company ? 'Najpierw wybierz organizację' : !s.projects ? 'Pobieranie…' : s.projects.length ? 'Wybierz projekt' : 'Brak projektów'}</option>
        {s.projects?.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
      </select>}
      {draft.company && s.source && (s.source.state !== 'ready' || s.source.revision !== view.revision) &&
        <p role="alert">Nie potwierdzono aktualnej listy. Odśwież Paperclip.</p>}
      <label className="grid gap-1">Maksymalny dostęp
        <select className={selectStyle} value={draft.profile} onChange={event => setDraft({ ...draft, profile: event.target.value as Profile, services: [] })}>
          <option value="read-only">Tylko odczyt</option><option value="developer">Odczyt i zapis</option>
        </select>
      </label>
      <fieldset className="grid gap-1"><legend className="font-medium">Narzędzia i usługi</legend>
        {paperclipServices.map(service => <label key={service} className="flex min-h-9 items-center gap-2 has-disabled:text-muted-foreground">
          <input type="checkbox" className="size-4 shrink-0 accent-primary" disabled={draft.profile !== 'developer' || !s.allowed(service)}
            checked={s.services.includes(service)} onChange={event => setDraft({ ...draft, services: event.target.checked
              ? [...draft.services, service] : draft.services.filter(item => item !== service) })} />
          {names[service]}{!s.allowed(service) && ' · niedostępne'}
        </label>)}
      </fieldset>
      <p className="text-xs text-muted-foreground">Odczyt obejmuje pliki projektu, także .env. Usługi wymagają zapisu. Zmiana lub cofnięcie dostępu może zatrzymać sesje tego projektu.</p>
      {!create && <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={!s.choice} onClick={() => void s.send(csrf, 'share')}>Zapisz i udostępnij</Button>
        {linked && <Button type="button" variant="ghost" onClick={s.reload}>Anuluj</Button>}
      </div>}
    </fieldset>}
    {s.error && <p role="alert" className="text-destructive">{s.error}</p>}
  </div>
}
