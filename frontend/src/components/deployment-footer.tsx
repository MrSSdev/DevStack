import { useEffect, useState } from 'react'
import { request } from '@/lib/api'

type Versions = {
  core: { version: string|null; source: 'git'|'modified'|'unknown'; revision: string|null }
  widgets: { status: 'installed'|'absent'|'unavailable'|'stale'; version?: string; checkedAt?: number }
}

const refreshMs = 30_000
const semver = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/

export function DeploymentFooter() {
  const [versions, setVersions] = useState<Versions|null>(null)
  useEffect(() => {
    let stopped = false
    let pending: AbortController|undefined
    let timer: number|undefined
    const clearTimer = () => window.clearTimeout(timer)
    async function read() {
      clearTimer()
      if (stopped || pending || document.visibilityState !== 'visible') return
      const controller = new AbortController()
      pending = controller
      const timeout = window.setTimeout(() => controller.abort(), 5_000)
      try {
        const result = await request<Versions>('GET', '/api/versions', undefined, undefined, controller.signal)
        if (!stopped) setVersions(result)
      } catch {
        if (!stopped) setVersions(null)
      } finally {
        window.clearTimeout(timeout)
        pending = undefined
        if (!stopped && document.visibilityState === 'visible') timer = window.setTimeout(read, refreshMs)
      }
    }
    const resume = () => { void read() }
    resume()
    document.addEventListener('visibilitychange', resume)
    window.addEventListener('online', resume)
    return () => {
      stopped = true
      clearTimer()
      pending?.abort()
      document.removeEventListener('visibilitychange', resume)
      window.removeEventListener('online', resume)
    }
  }, [])

  const core = versions?.core
  const version = core?.version
  const validCore = typeof version === 'string' && version.length <= 80 && semver.test(version)
  const revision = validCore && core?.source === 'git' && typeof core.revision === 'string' && /^[a-f0-9]{40}$/.test(core.revision)
    ? core.revision : null
  const coreLabel = !validCore ? 'DevStack · wersja nieznana' : `DevStack ${version} · ${
    revision ? revision.slice(0, 7) : core?.source === 'modified' ? 'źródła zmodyfikowane' : 'rewizja nieznana'}`

  const widgets = versions?.widgets
  const msix = widgets?.version
  let widgetsLabel = 'Widgets · odczyt niedostępny'
  if (widgets?.status === 'installed' && typeof msix === 'string' &&
      /^(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){3}$/.test(msix) &&
      msix.split('.').every(part => Number(part) <= 65535)) widgetsLabel = `Widgets ${msix}`
  if (widgets?.status === 'absent') widgetsLabel = 'Widgets · niezainstalowane'
  if (widgets?.status === 'stale') widgetsLabel = 'Widgets · odczyt nieaktualny'
  const checkedAt = widgets?.checkedAt
  const checked = typeof checkedAt === 'number' && Number.isFinite(checkedAt) && checkedAt > 0 && checkedAt < 2 ** 40
    ? new Date(checkedAt * 1_000).toLocaleString('pl-PL') : null

  return <footer className="mt-auto flex flex-wrap items-start justify-between gap-2 border-t pt-3 text-xs text-muted-foreground">
    {revision ? <details className="min-w-0 max-w-full">
      <summary className="cursor-pointer break-words" title={revision}>{coreLabel}</summary>
      <div className="mt-1 break-all font-mono">{revision}</div>
    </details> : <span className="min-w-0 break-words">{coreLabel}</span>}
    <span title={checked ? `Ostatni odczyt ${checked}` : undefined}>{widgetsLabel}</span>
    <span>PHP 8.5 · localhost</span>
  </footer>
}
