import { useEffect, useState } from 'react'
import { ExternalLink, GitFork, Github, RefreshCw, Unlink } from 'lucide-react'
import { PageHeader } from '@/components/page-header'
import { StateBadge } from '@/components/ai-panel/panel-state'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import {
  creationCatalogue, githubStatus, manageLink, repositoryRows, submitManifest, validConnection, validProject, withdrawal,
  type Access, type AccessDraft, type Approval, type Connection, type ProjectAccess,
} from '@/lib/github'

const labels = {
  disconnected: 'Niepołączono', pending: 'Oczekiwanie na połączenie',
  ready: 'Połączono', unavailable: 'Stan niepotwierdzony',
}
const selectStyle = 'min-h-10 w-full min-w-0 rounded-lg border bg-background px-2 text-sm text-foreground'

function useGitHub<T extends Connection>(path: string, validate: (data: T) => boolean, poll = false) {
  const [snapshot, setSnapshot] = useState<{ data: T; started: number }>()
  const [failed, setFailed] = useState(false)
  const [posting, setPosting] = useState(false)
  const [checking, setChecking] = useState(false)
  const [version, setVersion] = useState(0)
  const refresh = () => { setChecking(true); setVersion(value => value + 1) }
  function setSaving(start: boolean) {
    setPosting(start)
    if (!start) refresh()
  }

  useEffect(() => {
    if (!path) {
      setSnapshot(undefined)
      setFailed(false)
      setChecking(false)
      return
    }
    if (posting) return
    const controller = new AbortController()
    let timer: number
    async function read() {
      try {
        if (document.hidden && poll) return
        const started = performance.now()
        const data = await request<T>('GET', path, undefined, undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
        if (!validate(data)) throw new Error()
        if (!controller.signal.aborted) {
          setSnapshot({ data, started })
          setFailed(false)
        }
      } catch {
        if (!controller.signal.aborted) setFailed(true)
      } finally {
        if (!controller.signal.aborted) {
          setChecking(false)
          if (poll) timer = window.setTimeout(read, 10000)
        }
      }
    }
    // Returning from GitHub can restore the page from the back/forward
    // cache, unhide its tab or refocus a window. Coalesce these signals.
    let returning: number
    const visible = () => {
      window.clearTimeout(returning)
      if (!document.hidden) returning = window.setTimeout(refresh, 150)
    }
    const restored = (event: PageTransitionEvent) => { if (event.persisted) visible() }
    document.addEventListener('visibilitychange', visible)
    if (path === '/api/github') {
      window.addEventListener('focus', visible)
      window.addEventListener('pageshow', restored)
    }
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.clearTimeout(returning)
      document.removeEventListener('visibilitychange', visible)
      window.removeEventListener('focus', visible)
      window.removeEventListener('pageshow', restored)
    }
  }, [path, validate, poll, posting, version])

  return { data: snapshot?.data, started: snapshot?.started ?? 0, failed, saving: posting || checking, setSaving, refresh }
}

function Refresh({ disabled, onClick }: { disabled: boolean; onClick: () => void }) {
  return <Button type="button" variant="outline" className="min-h-10" disabled={disabled} onClick={onClick}>
    <RefreshCw />Odśwież
  </Button>
}

function ConnectionState({ data, failed }: { data?: Connection; failed: boolean }) {
  if (failed) return <p role="alert" className="text-sm text-destructive">Nie udało się potwierdzić stanu GitHub.</p>
  if (!data) return <p role="status" className="text-sm text-muted-foreground">Sprawdzanie połączenia…</p>
  return <div className="space-y-2" role="status">
    <div className="flex flex-wrap items-center gap-2">
      <StateBadge ready={data.state === 'ready'}>{data.configured === false ? 'Wyłączono' : labels[data.state]}</StateBadge>
      {data.owner && <span className="font-medium">{data.owner}</span>}
    </div>
    {data.message && <p className="text-sm text-muted-foreground">{data.message}</p>}
  </div>
}

export function GitHubView({ csrf }: { csrf: string }) {
  const { data, failed, saving, setSaving, refresh } = useGitHub('/api/github', validConnection)
  const [confirmation, setConfirmation] = useState<string>()
  const manage = !failed && data ? manageLink(data.manage_url) : undefined

  async function connect(button: HTMLButtonElement) {
    if (saving || failed || data?.state !== 'disconnected' || data.configured === false) return
    setSaving(true)
    try {
      await runOperation<{ form?: { url: string; manifest: string } }>('/api/github/connect', csrf, {}, {
        title: 'Łączenie z GitHub',
        onResult: result => {
          if (button.isConnected) submitManifest(result.form)
          return 'Przygotowano połączenie z GitHub.'
        },
      })
    } finally { setSaving(false) }
  }

  async function disconnect() {
    if (saving || !data || confirmation !== data.revision) return
    setSaving(true)
    try {
      await runOperation('/api/github/disconnect', csrf, { revision: data.revision }, { title: 'Rozłączanie GitHub' })
    } finally {
      setConfirmation(undefined)
      setSaving(false)
    }
  }

  return <div className="grid min-w-0 gap-3 text-sm wrap-anywhere">
    <PageHeader title="GitHub" actions={<Refresh disabled={saving} onClick={refresh} />} />
    <Card>
      <CardHeader><CardTitle>Połączenie z GitHub</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <ConnectionState data={data} failed={failed} />
        {!failed && data?.state === 'disconnected' && data.configured !== false && <>
          <p>Na stronie GitHub wybierzesz repozytoria dostępne dla DevStack. Dostęp dla projektu ustawisz w karcie DevStack Tools.</p>
          <Button type="button" disabled={saving} className="min-h-10" onClick={event => void connect(event.currentTarget)}>
            <Github />Połącz z GitHub
          </Button>
        </>}
        {data && data.state !== 'disconnected' && <>
          <div className="flex flex-wrap items-center gap-2">
            {manage && <a className="inline-flex min-h-10 items-center gap-1.5 rounded-lg border px-3 font-medium hover:bg-secondary"
                           href={manage} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="size-4" />Konfiguracja w GitHub
            </a>}
            {confirmation !== data.revision && <Button type="button" variant="outline" disabled={saving}
              className="min-h-10" onClick={() => setConfirmation(data.revision)}><Unlink />Rozłącz w DevStack</Button>}
          </div>
          {confirmation === data.revision && <div className="space-y-2 rounded-lg border p-3">
            <p>Rozłączenie wyłączy GitHub we wszystkich projektach i może zatrzymać wykonania korzystające z tego dostępu.
              Lokalne repozytoria pozostaną na dysku. Nie można cofnąć operacji już wysłanych do GitHub.</p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" className="min-h-10" disabled={saving} variant="destructive" onClick={disconnect}>Rozłącz</Button>
              <Button type="button" className="min-h-10" disabled={saving} variant="outline" onClick={() => setConfirmation(undefined)}>Anuluj</Button>
            </div>
          </div>}
        </>}
      </CardContent>
    </Card>
    {!failed && data?.state === 'ready' && <Card>
      <CardHeader><CardTitle>Repozytoria dostępne dla DevStack ({data.repositories.length})</CardTitle></CardHeader>
      <CardContent>
        <p className="text-muted-foreground">Dostęp do repozytoriów przypiszesz osobno w karcie DevStack Tools każdego projektu.</p>
        <ul className="mt-2 divide-y">{data.repositories.map(repo =>
          <li key={repo.id} className="flex items-center gap-2 py-2"><GitFork className="size-4 shrink-0" />{repo.name}</li>
        )}</ul>
      </CardContent>
    </Card>}
  </div>
}

function PendingApproval({ approval, started, canApprove, saving, decide }: {
  approval: Approval; started: number; canApprove: boolean; saving: boolean; decide: (allow: boolean) => void
}) {
  const [now, setNow] = useState(() => performance.now())
  const expires = started + approval.expires_in * 1000
  useEffect(() => {
    const timer = window.setInterval(() => setNow(performance.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const remaining = Math.ceil((expires - now) / 1000)
  return <section className="space-y-2 rounded-xl border border-orange-300 p-3 dark:border-orange-800">
    <h3 className="font-semibold">Zgoda na zapis · {approval.issue}</h3>
    <p>Zgoda obejmie zapis w tych repozytoriach w ramach bieżącego wykonania zadania.</p>
    <ul className="list-inside list-disc">{approval.repositories.map(name => <li key={name}>{name}</li>)}</ul>
    <p className="text-xs text-muted-foreground">{remaining > 0 ? `Czas na decyzję · ${remaining} s` : 'Czas na decyzję minął.'}</p>
    <div className="flex flex-wrap gap-2">
      <Button type="button" className="min-h-10" disabled={!canApprove || saving || remaining <= 0}
              onClick={() => decide(true)}>Zatwierdź zakres</Button>
      <Button type="button" className="min-h-10" disabled={saving || remaining <= 0}
              variant="outline" onClick={() => decide(false)}>Odrzuć</Button>
    </div>
  </section>
}

// The project endpoint reads only local state. Refresh the catalogue
// through the central view and poll pending requests only while expanded.
export function useGitHubProject(slug: string | undefined, expanded: boolean) {
  const project = useGitHub(slug ? '/api/github/project/' + encodeURIComponent(slug) : '', validProject, expanded)
  return { ...project, status: githubStatus(project.data, project.failed) }
}

type GitHubProjectProps = {
  slug: string; csrf: string; project: ReturnType<typeof useGitHubProject>
}

export function EmergencyGitHubAccess({ slug, csrf }: { slug: string; csrf: string }) {
  const project = useGitHubProject(slug, false)
  return <WithdrawAccess slug={slug} csrf={csrf} project={project} emergency />
}

function WithdrawAccess({ slug, csrf, project, emergency }: GitHubProjectProps & { emergency?: boolean }) {
  const { data, failed, saving, setSaving, refresh } = project
  const [confirmation, setConfirmation] = useState<string>()

  async function revoke(retryStop: boolean) {
    const body = withdrawal(slug, data, retryStop ? data?.revision : confirmation, retryStop)
    if (!body || failed || saving) return
    setSaving(true)
    try {
      await runOperation<ProjectAccess>('/api/github/project', csrf, body, {
        title: retryStop ? 'Ponowienie zatrzymania wykonania' : 'Cofanie dostępu do GitHub', description: slug,
        onResult: result => {
          if (!validProject(result) || result.settling || result.selected.length !== body.repositories.length ||
              result.selected.some((row, i) => row.id !== body.repositories[i].id || row.access !== body.repositories[i].access)) {
            throw new Error('Nie potwierdzono zakończenia operacji GitHub. Sprawdź bieżący stan.')
          }
          return retryStop ? 'Potwierdzono zatrzymanie wykonania.' : 'Cofnięto dostęp projektu do GitHub.'
        },
      })
    } finally { setConfirmation(undefined); setSaving(false) }
  }

  if (failed) return <div className="flex flex-wrap items-center gap-2">
    <ConnectionState failed /><Refresh disabled={saving} onClick={refresh} />
  </div>
  if (!data || (!data.selected.length && !data.settling)) return null
  return <div role="group" aria-label="Dostęp projektu do GitHub"
    className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border p-3 text-sm wrap-anywhere">
    {emergency && data.selected.length > 0 && <span>GitHub · {data.selected.map(row => row.name).join(', ')}</span>}
    {data.settling && confirmation !== data.revision && <>
      <span>GitHub · zatrzymanie wykonania nadal wymaga potwierdzenia. Zapisany zakres pozostanie bez zmian.</span>
      <Button type="button" className="min-h-10" variant="outline" disabled={saving} onClick={() => revoke(true)}>
        Ponów zatrzymanie
      </Button>
    </>}
    {emergency && data.selected.length > 0 && (confirmation !== data.revision ?
      <Button type="button" className="min-h-10" variant="outline" disabled={saving} onClick={() => setConfirmation(data.revision)}>
        Cofnij dostęp projektu do GitHub
      </Button> : <>
        <p className="w-full">Cofnięcie dotyczy tylko tego projektu i może zatrzymać jego wykonania.
          Nie można cofnąć operacji już wysłanych do GitHub.</p>
        <Button type="button" className="min-h-10" variant="destructive" disabled={saving} onClick={() => revoke(false)}>Potwierdź cofnięcie</Button>
        <Button type="button" className="min-h-10" variant="outline" disabled={saving} onClick={() => setConfirmation(undefined)}>Anuluj</Button>
      </>)}
  </div>
}

function RepositoryFields({ value, onChange }: { value: Access | 'none'; onChange: (access: Access | 'none') => void }) {
  return <>
    <label className="grid gap-1">Dostęp
      <select className={selectStyle} value={value === 'ask' ? 'write' : value}
              onChange={event => onChange(event.target.value === 'write' ? 'ask' :
                event.target.value === 'read' ? 'read' : 'none')}>
        <option value="none">Brak dostępu</option>
        <option value="read">Odczyt</option>
        <option value="write">Odczyt i zapis</option>
      </select>
    </label>
    {(value === 'ask' || value === 'write') && <label className="grid gap-1">Zgoda na zapis
      <select className={selectStyle} value={value}
              onChange={event => onChange(event.target.value === 'write' ? 'write' : 'ask')}>
        <option value="ask">Pytaj o zgodę</option>
        <option value="write">Zezwalaj bez potwierdzania</option>
      </select>
    </label>}
  </>
}

export function useGitHubCreation(local: boolean, available: boolean) {
  const [enabled, setEnabled] = useState(false)
  const [draft, setDraft] = useState<AccessDraft>()
  const active = local && enabled && available
  const { data, failed, saving, refresh } = useGitHub(active ? '/api/github' : '', validConnection)
  const catalogue = active && !failed ? creationCatalogue(data, draft) : undefined
  const choice = !saving ? catalogue?.choice : undefined

  function toggle(value: boolean) {
    setEnabled(value)
    setDraft(undefined)
  }
  useEffect(() => { if (!local) toggle(false) }, [local])

  function choose(id: number, access: Access | 'none') {
    if (!catalogue || saving) return
    setDraft({ revision: catalogue.revision, changes: { ...catalogue.changes, [id]: access } })
  }
  return { enabled: local && enabled, available, toggle, choose, catalogue, choice, data, failed, saving, refresh }
}

type GitHubCreation = ReturnType<typeof useGitHubCreation>

export function GitHubChoice({ github, busy }: { github: GitHubCreation; busy: boolean }) {
  const { enabled, available, toggle, data, failed, saving, refresh, catalogue, choose } = github
  if (!available && !enabled) return null
  return <section className="grid min-w-0 gap-3 border-t pt-3 text-sm wrap-anywhere" aria-labelledby="create-github-label">
    <div className="flex items-center justify-between gap-3">
      <label id="create-github-label" htmlFor="create-github" className="flex items-center gap-2 font-medium">
        <Github className="size-4 shrink-0" />Przypisz repozytoria GitHub
      </label>
      <Switch id="create-github" checked={enabled} disabled={busy} onCheckedChange={toggle} />
    </div>
    {enabled && (!available ?
      <p role="alert">Sprawdź dostępność DevStack Tools i profil projektu lub wyłącz przypisanie GitHub, aby użyć tylko lokalnego Git.</p> :
      <>
        <p className="text-xs text-muted-foreground">Przypisanie określa dostęp projektu. DevStack nie ustawia adresu remote,
          nie klonuje kodu, nie publikuje plików i nie uruchamia zadań.</p>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <ConnectionState data={data} failed={failed} />
          <Refresh disabled={busy || saving} onClick={refresh} />
        </div>
        {catalogue ? <>
          {catalogue.createUrl && <div className="space-y-1">
            <a href={catalogue.createUrl} target="_blank" rel="noopener noreferrer"
              className="inline-flex min-h-10 items-center gap-2 rounded-lg border px-3 font-medium hover:bg-secondary">
              <ExternalLink className="size-4" />Utwórz repozytorium w GitHub
            </a>
            <p className="text-xs text-muted-foreground">W GitHub udostępnij nowe repozytorium aplikacji. Wróć tutaj, odśwież listę i wybierz dostęp.</p>
          </div>}
          {catalogue.stale && <p role="alert">Lista repozytoriów zmieniła się. Wybierz dostęp ponownie.</p>}
          {!catalogue.rows.length && <p>Brak repozytoriów dostępnych dla tej instalacji.</p>}
          {catalogue.rows.map(row => <fieldset key={row.id} disabled={busy || saving}
            className="grid min-w-0 gap-2 rounded-xl border p-3 sm:grid-cols-2">
            <legend className="max-w-full px-1 font-medium">{row.name}</legend>
            <RepositoryFields value={row.value} onChange={access => choose(row.id, access)} />
          </fieldset>)}
          {!!catalogue.rows.length && !catalogue.choice && !catalogue.stale &&
            <p className="text-xs text-muted-foreground">Wybierz dostęp do co najmniej jednego repozytorium lub wyłącz przypisanie GitHub.</p>}
        </> : !failed && data?.state === 'ready' && <p role="alert">Brak potwierdzonej wersji katalogu. Odśwież listę.</p>}
        <a href="#/extensions/github" target="_blank" rel="noopener noreferrer" className="w-fit underline underline-offset-4">
          Ustawienia połączenia GitHub
        </a>
      </>)}
  </section>
}

export function GitHubPreview({ github }: { github: GitHubCreation }) {
  if (!github.enabled) return null
  return <div className="space-y-1 border-t pt-3 text-sm wrap-anywhere">
    <strong>GitHub</strong>
    {github.choice ? github.catalogue?.selected.map(row => <p key={row.id}>{row.name} · {row.value === 'read' ?
      'Odczyt' : row.value === 'ask' ? 'Odczyt i zapis za zgodą' : 'Odczyt i zapis bez potwierdzania'}</p>) :
      <p className="text-muted-foreground">Oczekiwanie na wybór repozytoriów i dostępu</p>}
  </div>
}

export function GitHubProject({ slug, csrf, project }: GitHubProjectProps) {
  const { data, started, failed, saving, setSaving, refresh } = project
  const [draft, setDraft] = useState<AccessDraft>()
  const ready = !failed && data?.state === 'ready'
  const editable = ready && data.editable
  const stale = draft && data && draft.revision !== data.revision
  const changes = draft && !stale ? draft.changes : {}
  const rows = data ? repositoryRows(data).map(row => {
    const change = changes[row.id]
    // An interrupted catalogue lookup can never turn an earlier draft into a grant.
    const value = change && (change === 'none' || editable && row.available) ? change : row.access
    return { ...row, value }
  }) : []
  const changed = rows.some(row => row.value !== row.access)
  const approval = data?.pending
  const canApprove = editable && !changed && !!approval && approval.repositories.every(name =>
    rows.some(row => row.name === name && row.available && row.access === 'ask'))

  function choose(id: number, access: Access | 'none') {
    if (!data || saving) return
    setDraft({ revision: data.revision, changes: { ...changes, [id]: access } })
  }

  async function save() {
    if (!data || saving || !changed || stale) return
    const repositories = rows.flatMap(row => row.value === 'none' ? [] : [{ id: row.id, access: row.value }])
    setSaving(true)
    try {
      const result = await runOperation('/api/github/project', csrf,
        { slug, revision: data.revision, repositories }, { title: 'Zapis dostępu do GitHub', description: slug })
      if (result) setDraft(undefined)
    } finally { setSaving(false) }
  }

  async function decide(allow: boolean) {
    if (!approval || saving || (allow && !canApprove) || performance.now() >= started + approval.expires_in * 1000) return
    setSaving(true)
    try {
      const { id, revision } = approval
      await runOperation('/api/github/approval', csrf, { slug, id, revision, allow },
        { title: allow ? 'Zatwierdzanie zakresu zapisu' : 'Odrzucanie zakresu zapisu', description: approval.issue })
    } finally { setSaving(false) }
  }

  return <div className="grid min-w-0 gap-3 text-sm wrap-anywhere">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <ConnectionState data={data} failed={failed} />
      <Refresh disabled={saving} onClick={refresh} />
    </div>
    {!ready && <a href="#/extensions/github" className="w-fit underline underline-offset-4">Ustawienia połączenia GitHub</a>}
    {!failed && data?.settling && !changed && <WithdrawAccess slug={slug} csrf={csrf} project={project} />}
    {approval && <PendingApproval key={approval.revision} approval={approval} started={started}
      canApprove={canApprove} saving={saving} decide={decide} />}
    {data && <>
      {approval && !canApprove && <p className="text-muted-foreground">
        {changed ? 'Przed decyzją zapisz lub anuluj zmiany dostępu.' : 'Nie potwierdzono uprawnień do całego zakresu zapisu.'}
      </p>}
      {!editable && (data.selected.length > 0 || ready) &&
        <p className="text-muted-foreground">{data.selected.length > 0 && 'Możesz cofnąć zapisane przydziały. '}
          Nowy dostęp wymaga potwierdzenia połączenia i gotowości projektu.</p>}
      {ready && !rows.length && <p>Brak dostępnych repozytoriów. Sprawdź <a href="#/extensions/github" className="underline">konfigurację GitHub</a>.</p>}
      {stale && <p role="alert">Ustawienia zmieniły się podczas edycji. Sprawdź aktualne wartości przed ponownym wyborem.</p>}
      {rows.filter(row => editable || row.access !== 'none').map(row => {
        const { value } = row
        const withdrawOnly = !editable || !row.available
        return <fieldset key={row.id} disabled={saving} className="grid min-w-0 gap-2 rounded-xl border p-3 sm:grid-cols-2">
          <legend className="max-w-full px-1 font-medium">{row.name}</legend>
          {!row.available && ready && <p className="text-xs text-muted-foreground sm:col-span-2">Poza aktualną listą repozytoriów GitHub.</p>}
          {withdrawOnly ? <div className="flex flex-wrap items-center justify-between gap-2 sm:col-span-2">
            <span>{value === 'none' ? 'Do cofnięcia' : row.access === 'read' ? 'Odczyt' :
              row.access === 'ask' ? 'Zapis za zgodą' : 'Odczyt i zapis'}</span>
            <Button type="button" variant="outline" className="min-h-10"
                    onClick={() => choose(row.id, value === 'none' ? row.access : 'none')}>
              {value === 'none' ? 'Anuluj cofnięcie' : 'Cofnij dostęp'}
            </Button>
          </div> : <RepositoryFields value={value} onChange={access => choose(row.id, access)} />}
        </fieldset>
      })}
      {changed && <div className="space-y-2">
        <p>Zmiana zakresu może zatrzymać wykonanie korzystające z tego dostępu.
          Nie można cofnąć operacji już wysłanych do GitHub.</p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" className="min-h-10" disabled={saving} onClick={save}>Zapisz dostęp</Button>
          <Button type="button" className="min-h-10" disabled={saving} variant="outline" onClick={() => setDraft(undefined)}>Anuluj</Button>
        </div>
      </div>}
    </>}
  </div>
}
