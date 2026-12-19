import { useCallback, useEffect, useRef, useState } from 'react'
import type { GitHubNotice } from '@/lib/notification-client'
import { ChevronDown, ExternalLink, GitFork, Github, RefreshCw, Unlink } from 'lucide-react'
import { PageHeader } from '@/components/page-header'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { accessLabels, GitHubRepositories } from '@/components/github-repositories'
import { Switch } from '@/components/ui/switch'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { request, runOperation } from '@/lib/api'
import {
  creationCatalogue, githubStatus, manageLink, repositoryRows, repositoryUpdate, submitManifest, validConnection, validProject, pendingRequests,
  type AccessDraft, type Approval, type Connection, type ProjectAccess, type RepositoryChange,
} from '@/lib/github'

const labels = {
  disconnected: 'Niepołączono', pending: 'Oczekiwanie na połączenie',
  ready: 'Połączono', unavailable: 'Stan niepotwierdzony',
}

function useGitHub<T extends Connection>(path: string, validate: (data: T) => boolean, poll = false) {
  const [snapshot, setSnapshot] = useState<{ data: T; started: number }>()
  const [failed, setFailed] = useState(false)
  const [posting, setPosting] = useState(false)
  const [checking, setChecking] = useState(false)
  const [version, setVersion] = useState(0)
  const refresh = useCallback(() => { setChecking(true); setVersion(value => value + 1) }, [])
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
          AbortSignal.any([controller.signal, AbortSignal.timeout(path === '/api/github' ? 60000 : 15000)]))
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
      if (!document.hidden) {
        setChecking(true)
        returning = window.setTimeout(refresh, 150)
      }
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
      <Badge className={data.state === 'ready' ? 'text-emerald-700 dark:text-emerald-300' : undefined}>{data.configured === false ? 'Wyłączono' : labels[data.state]}</Badge>
      {data.owner && <span className="font-medium">{data.owner}</span>}
    </div>
    {(data.app_slug || data.installation_id) && <div className="flex flex-wrap gap-x-4 text-sm">
      {data.app_slug && <span>GitHub App · <strong>{data.app_slug}</strong></span>}
      {data.installation_id && <span>Instalacja · <strong>#{data.installation_id}</strong></span>}
    </div>}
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
      await runOperation<Connection & { form?: { url: string; manifest: string } }>('/api/github/connect', csrf, {}, {
        title: 'Łączenie z GitHub',
        onResult: result => {
          if (!result.form) {
            if (!validConnection(result) || result.state === 'disconnected') throw new Error('Nie potwierdzono połączenia z GitHub.')
            return result.message || labels[result.state]
          }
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
          <p>Po połączeniu wybierz w GitHub repozytoria dostępne dla DevStack. Dostęp dla projektu ustawisz osobno w karcie DevStack Tools.</p>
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
            <p>Rozłączenie wyłączy GitHub i usunie przypisania oraz zgody we wszystkich projektach.
              Lokalne repozytoria i rejestracja aplikacji GitHub pozostaną zachowane. Nie można cofnąć operacji już wysłanych do GitHub.</p>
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

function PendingApproval({ slug, approval, started, canApprove, saving, decide }: {
  slug: string; approval: Approval; started: number; canApprove: boolean; saving: boolean; decide: (allow: boolean) => void
}) {
  const [now, setNow] = useState(() => performance.now())
  const expires = started + approval.expires_in * 1000
  useEffect(() => {
    const timer = window.setInterval(() => setNow(performance.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const remaining = Math.ceil((expires - now) / 1000)
  return <section className="space-y-2 rounded-xl border border-orange-300 p-3 dark:border-orange-800">
    <h3 className="font-semibold">Zgoda na zapis · {slug}</h3>
    <p>Repozytorium · <strong>{approval.repositories[0]}</strong></p>
    <p>Kontekst · <code>{approval.context}</code></p>
    <p>Zgoda obejmie wszystkich wykonawców tego projektu dla wskazanego repozytorium.</p>
    <p className="text-xs text-muted-foreground">{remaining > 0
      ? `Zgoda wygaśnie za ${Math.floor(remaining / 60)} min ${remaining % 60} s. Czas biegnie od zgłoszenia prośby.`
      : 'Czas na decyzję minął.'}</p>
    <div className="flex flex-wrap gap-2">
      <Button type="button" className="min-h-10" disabled={!canApprove || saving || remaining <= 0}
              onClick={() => decide(true)}>Zezwól na zapis</Button>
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

export function useGitHubCreation(visible: boolean, available: boolean) {
  const [enabled, setEnabled] = useState(false)
  const [draft, setDraft] = useState<AccessDraft>()
  const active = visible && enabled && available
  const { data, failed, saving, refresh } = useGitHub(active ? '/api/github' : '', validConnection)
  const catalogue = active && !failed ? creationCatalogue(data, draft) : undefined
  const choice = !saving ? catalogue?.choice : undefined

  function toggle(value: boolean) {
    setEnabled(value)
    setDraft(undefined)
  }
  useEffect(() => { if (!visible) toggle(false) }, [visible])

  function choose({ revision, row, access }: RepositoryChange) {
    if (!catalogue || saving || revision !== catalogue.revision) return false
    setDraft({ revision, changes: { ...catalogue.changes, [row.id]: access } })
    return true
  }
  return { enabled: visible && enabled, available, toggle, choose, catalogue, choice, data, failed, saving, refresh }
}

type GitHubCreation = ReturnType<typeof useGitHubCreation>

export function GitHubChoice({ github, busy }: { github: GitHubCreation; busy: boolean }) {
  const { enabled, available, toggle, data, failed, saving, refresh, catalogue, choose } = github
  if (!available && !enabled) return null
  return <section className="grid min-w-0 gap-3 rounded-xl border p-3 text-sm wrap-anywhere" aria-labelledby="create-github-label">
    <div className="flex items-center justify-between gap-3">
      <label id="create-github-label" htmlFor="create-github" className="flex items-center gap-2 font-medium">
        <Github className="size-4 shrink-0" />Przypisz repozytoria GitHub
      </label>
      <Switch id="create-github" checked={enabled} disabled={busy} onCheckedChange={toggle} />
    </div>
    {enabled && (!available ?
      <p role="alert">Sprawdź dostępność DevStack Tools albo wyłącz przypisanie GitHub.</p> :
      <>
        <p className="text-xs text-muted-foreground">Przypisanie określa dostęp projektu. DevStack nie ustawia adresu remote,
          nie klonuje kodu ani nie publikuje plików.</p>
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
          <GitHubRepositories revision={catalogue.revision} creation editable ready disabled={busy || saving}
            rows={catalogue.rows.map(({ id, name, value }) => ({ id, name, access: value, available: true }))} save={choose} />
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
    {github.choice ? github.catalogue?.selected.map(row => <p key={row.id}>{row.name} · {accessLabels[row.value]}</p>) :
      <p className="text-muted-foreground">Oczekiwanie na wybór repozytoriów i dostępu</p>}
  </div>
}

export function GitHubProject({ slug, csrf, project, openedRequest, dismissRequest }: GitHubProjectProps & {
  openedRequest?: GitHubNotice; dismissRequest?: () => void
}) {
  const { data, started, failed, saving, setSaving, refresh } = project
  const ready = !failed && data?.state === 'ready'
  const editable = ready && data.editable
  const rows = data ? repositoryRows(data) : []
  const [withdrawRevision, setWithdrawRevision] = useState<string>()
  const queue = pendingRequests(data)
  const approval = openedRequest ? queue.find(request => request.id === openedRequest.id) : queue[0]
  const differentRequest = !!openedRequest && !approval
  const target = useRef<HTMLDivElement>(null)
  const shown = useRef<GitHubNotice | undefined>(undefined)
  // The badge can be mounted before the project response. Focus once per
  // click, after the decision or expired-message layout is available.
  useEffect(() => {
    if (!openedRequest || saving || shown.current === openedRequest || !target.current) return
    const element = target.current
    shown.current = openedRequest
    element.focus({ preventScroll: true })
    element.scrollIntoView({ block: element.offsetHeight + 96 > window.innerHeight ? 'start' : 'center' })
  }, [openedRequest, saving, ready, failed])
  const canApprove = editable && !!approval && approval.repositories.every(name =>
    rows.some(row => row.name === name && row.available && row.access === 'ask'))

  async function save(change?: RepositoryChange) {
    if (!data || saving || failed) return false
    const update = change ? repositoryUpdate(data, change)
      : withdrawRevision === data.revision && data.selected.length ? { revision: withdrawRevision, repositories: [] } : undefined
    if (!update) return false
    setSaving(true)
    try {
      const result = await runOperation<ProjectAccess>('/api/github/project', csrf, { slug, ...update }, {
        title: 'Zapis dostępu do GitHub', description: slug,
        onResult: saved => {
          if (!validProject(saved) || saved.selected.length !== update.repositories.length ||
              update.repositories.some(row => !saved.selected.some(item => item.id === row.id && item.access === row.access))) {
            throw new Error('Nie potwierdzono zmiany dostępu do GitHub. Sprawdź bieżący stan.')
          }
        },
      })
      return !!result
    } finally {
      setWithdrawRevision(undefined)
      setSaving(false)
    }
  }

  async function decide(allow: boolean) {
    if (!approval || saving || (allow && !canApprove) || performance.now() >= started + approval.expires_in * 1000) return
    setSaving(true)
    try {
      const { id, revision } = approval
      const result = await runOperation('/api/github/approval', csrf, { slug, id, revision, allow },
        { title: allow ? 'Zatwierdzanie zakresu zapisu' : 'Odrzucanie zakresu zapisu', description: slug + ' · ' + approval.repositories[0] })
      if (result) dismissRequest?.()
    } finally { setSaving(false) }
  }

  return <div className="grid min-w-0 gap-3 text-sm wrap-anywhere">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <ConnectionState data={data} failed={failed} />
      <Refresh disabled={saving} onClick={refresh} />
    </div>
    <a href="#/extensions/github" className="w-fit underline underline-offset-4">Ustawienia połączenia i katalog GitHub</a>
    {queue.length > 1 && <p>Oczekujące prośby o zapis · {queue.length}</p>}
    {(approval || (differentRequest && !saving)) && <div ref={target} tabIndex={-1} className="scroll-mt-20 rounded-xl outline-none">
      {differentRequest && <div role="status" className="space-y-2">
        <p>{ready ? 'Prośba z powiadomienia nie jest już aktywna.' : 'Nie udało się potwierdzić stanu prośby. Odśwież sekcję GitHub.'}</p>
        {ready && queue.length > 0 && <Button type="button" variant="outline" onClick={dismissRequest}>Pokaż aktualną prośbę</Button>}
      </div>}
      {approval && <PendingApproval key={approval.revision} slug={slug} approval={approval} started={started}
        canApprove={canApprove} saving={saving || failed} decide={decide} />}
    </div>}
    {data && <>
      {approval && !canApprove && <p className="text-muted-foreground">
        Nie potwierdzono uprawnień do zapisu w tym repozytorium.
      </p>}
      {!failed && !editable && (data.selected.length > 0 || ready) &&
        <p className="text-muted-foreground">{data.selected.length > 0 && 'Możesz cofnąć zapisane przydziały. '}
          Nowy dostęp wymaga potwierdzenia połączenia i gotowości projektu.</p>}
      {ready && !rows.length && <p>Brak dostępnych repozytoriów.</p>}
      <GitHubRepositories revision={data.revision} rows={rows} editable={!!editable}
        ready={ready} failed={failed} disabled={saving} save={save} />
      {!failed && data.selected.length > 1 && (withdrawRevision === data.revision ?
        <div className="space-y-2 rounded-xl border p-3">
          <p>Usunąć wszystkie przypisania i zgody na zapis w projekcie <strong>{slug}</strong>?
            Repozytoria i dostęp innych projektów pozostaną bez zmian.</p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" className="min-h-11" variant="destructive" disabled={saving} onClick={() => void save()}>Potwierdź cofnięcie</Button>
            <Button type="button" className="min-h-11" variant="outline" disabled={saving} onClick={() => setWithdrawRevision(undefined)}>Anuluj</Button>
          </div>
        </div> :
        <Button type="button" className="min-h-11 justify-self-start" variant="outline" disabled={saving}
          onClick={() => setWithdrawRevision(data.revision)}>Cofnij wszystkie przypisania</Button>)}
    </>}
  </div>
}

export function GitHubTools({ slug, csrf, notice, handledNotice }: {
  slug: string; csrf: string; notice?: GitHubNotice; handledNotice: (notice: GitHubNotice) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const [openedRequest, setOpenedRequest] = useState<GitHubNotice>()
  const project = useGitHubProject(slug, expanded)
  const refresh = project.refresh
  useEffect(() => {
    if (!notice || notice.slug !== slug) return
    setExpanded(true)
    setOpenedRequest(notice)
    refresh()
    handledNotice(notice)
  }, [notice, slug, handledNotice, refresh])

  const count = pendingRequests(project.data).length
  const status = !project.data && !project.failed ? 'Sprawdzanie…'
    : !project.failed && count ? 'Do decyzji · ' + count
    : project.status === 'ready' ? 'Repozytoria · ' + project.data?.selected.length
    : project.status === 'inactive' ? 'Brak przypisań' : 'Sprawdź dostęp'
  return <Card>
    <CardHeader><CardTitle>DevStack Tools</CardTitle></CardHeader>
    <CardContent>
      <button type="button" className="flex min-h-11 w-full items-center gap-2 rounded-lg border px-3 text-sm font-medium hover:bg-secondary"
        aria-expanded={expanded} aria-controls="project-github" onClick={() => { setExpanded(!expanded); setOpenedRequest(undefined) }}>
        <Github className="size-4 shrink-0" />GitHub
        <Badge className="ml-auto">{status}</Badge>
        <ChevronDown className={expanded ? 'size-4 rotate-180' : 'size-4'} />
      </button>
      <div id="project-github" hidden={!expanded} className="mt-3">
        {expanded && <GitHubProject slug={slug} csrf={csrf} project={project}
          openedRequest={openedRequest} dismissRequest={() => setOpenedRequest(undefined)} />}
      </div>
    </CardContent>
  </Card>
}
