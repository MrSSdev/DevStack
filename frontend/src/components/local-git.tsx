import { useEffect, useState, type ReactNode } from 'react'
import { GitBranch, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { request, runOperation } from '@/lib/api'

const loginHint = 'Do inicjalizacji Git zaloguj się hasłem w panelu DevStack.'

export function LocalGitChoice({ checked, onChange, allowed, busy, children }: {
  checked: boolean; onChange: (enabled: boolean) => void; allowed: boolean; busy: boolean; children?: ReactNode
}) {
  return <div className="min-w-0 space-y-3 rounded-xl border p-3">
    <div className="flex items-center justify-between gap-3">
      <div className="space-y-1">
        <label htmlFor="create-git" className="flex items-center gap-2 text-sm font-medium">
          <GitBranch className="size-4" />Lokalne repozytorium Git
        </label>
        <p className="text-xs text-muted-foreground" id="create-git-hint">
          {allowed ? 'Utwórz puste repozytorium po przygotowaniu projektu. Pliki pozostaną bez zmian.' : loginHint}
        </p>
      </div>
      <Switch id="create-git" checked={checked} disabled={busy || (!allowed && !checked)}
              aria-describedby="create-git-hint" onCheckedChange={onChange} />
    </div>
    {checked && allowed && children}
  </div>
}

type Status = { state: string; message: string; revision?: string }

export function LocalGitStatus({ slug, csrf, allowed, busy }: {
  slug: string; csrf: string; allowed: boolean; busy: boolean
}) {
  const [view, setView] = useState<Status>()
  const [pending, setPending] = useState(false)
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    if (!allowed) return
    const controller = new AbortController()
    const { signal } = controller
    setView(undefined)
    void request<Status>('GET', '/api/projects/local-git/' + slug, undefined, undefined, signal).then(result => {
      if (!signal.aborted) setView(result)
    }).catch(() => {
      if (!signal.aborted) setView({ state: 'unknown', message: 'Nie potwierdzono stanu Git.' })
    })
    return () => controller.abort()
  }, [slug, allowed, refresh])

  async function initialize() {
    if (!allowed || busy || pending || view?.state !== 'absent' || !view.revision) return
    setPending(true)
    try {
      await runOperation('/api/projects/local-git', csrf, { slug, revision: view.revision },
        { title: 'Inicjalizacja lokalnego Git', description: slug })
    } finally {
      setPending(false)
      setRefresh(value => value + 1)
    }
  }

  return <div className="flex flex-wrap items-center justify-between gap-2">
    <div className="min-w-0 flex-1 basis-44">
      <p className="text-xs text-muted-foreground">Lokalny Git</p>
      <p className="text-sm" role="status">{allowed ? view?.message ?? 'Sprawdzanie…' : loginHint}</p>
    </div>
    {allowed && <div className="flex gap-1">
      {view?.state === 'absent' && view.revision &&
        <Button type="button" size="sm" variant="outline" disabled={busy || pending} onClick={initialize}>
          <GitBranch />Utwórz repozytorium
        </Button>}
      <Button type="button" size="icon" variant="ghost" aria-label="Odśwież stan Git" disabled={pending || !view}
              onClick={() => setRefresh(value => value + 1)}><RefreshCw /></Button>
    </div>}
  </div>
}
