import { useEffect, useState } from 'react'
import { Play, RefreshCw, Square } from 'lucide-react'
import { PageHeader } from './page-header'
import { QwenPaperclip } from './qwen-paperclip'
import { Button } from './ui/button'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { StateBadge } from './ai-panel/panel-state'
import { request, runOperation } from '@/lib/api'

type Status = {
  state: string; models?: string[]; last_ready?: number; can_start?: boolean; can_stop?: boolean
  reason?: string; slots?: { total: number; busy: number }
}
const labels: Record<string, string> = {
  checking: 'Sprawdzanie połączenia…', loading: 'Uruchamianie i ładowanie modelu',
  offline: 'Wyłączony lub niedostępny', unknown: 'Stan niepotwierdzony', error: 'Błąd odczytu stanu',
}

export function QwenView({ csrf }: { csrf: string }) {
  const [status, setStatus] = useState<Status>({ state: 'checking' })
  const [pending, setPending] = useState(false)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    if (pending) return
    const controller = new AbortController()
    let timer: number
    async function read() {
      try {
        const value = await request<Status>('GET', '/api/qwen', undefined, undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(9000)]))
        if (!controller.signal.aborted) setStatus(value)
      } catch {
        if (!controller.signal.aborted) setStatus({ state: 'error' })
      }
      if (!controller.signal.aborted) timer = window.setTimeout(read, 3000)
    }
    void read()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [pending, revision])

  const ready = status.state === 'ready' && !!status.models?.length
  const working = ready && !!status.slots?.busy
  async function change(action: 'start' | 'stop') {
    if (pending || (action === 'stop' && !window.confirm('Zatrzymasz serwer Qwen w Windows. Nowe zlecenia Qwen będą niedostępne do ponownego uruchomienia.'))) return
    setPending(true); setError('')
    try {
      await runOperation('/api/qwen', csrf, { action }, {
        title: action === 'start' ? 'Uruchamianie Qwen' : 'Zatrzymywanie Qwen',
        onError: reason => setError(reason instanceof Error ? reason.message : 'Nie potwierdzono operacji.'),
      })
      setStatus({ state: 'checking' })
    } finally { setPending(false) }
  }
  return <div className="space-y-3">
    <PageHeader title="Qwen" actions={<>
      <QwenPaperclip csrf={csrf} />
      <Button type="button" size="sm" variant="outline" disabled={pending}
        onClick={() => setRevision(n => n + 1)}><RefreshCw />Odśwież</Button>
    </>} />
    <Card>
      <CardHeader><CardTitle>Model lokalny</CardTitle></CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div role="status"><StateBadge ready={ready}>{working ? 'W trakcie pracy' : ready ? 'Gotowy' : labels[status.state] ?? labels.unknown}</StateBadge></div>
        {ready && <p className="font-medium wrap-anywhere">{status.models!.join(', ')}</p>}
        <p>llama.cpp · {ready ? 'Połączono' : status.reason === 'unconfigured' ? 'Brak konfiguracji' : status.state === 'offline' ? 'Brak połączenia' : 'Połączenie niepotwierdzone'}</p>
        {ready && status.slots && <p>Zajęte sloty · {status.slots.busy} / {status.slots.total}</p>}
        <p className="text-muted-foreground">Ostatnia potwierdzona dostępność · {status.last_ready ? new Date(status.last_ready * 1000).toLocaleString('pl-PL') : 'Brak odczytu'}</p>
        {status.can_start && <Button disabled={pending} onClick={() => void change('start')}><Play />Uruchom Qwen</Button>}
        {status.can_stop && !working && <Button variant="outline" disabled={pending} onClick={() => void change('stop')}><Square />Zatrzymaj Qwen</Button>}
        {working && <p>Zatrzymanie serwera jest zablokowane podczas inferencji. Poczekaj na zwolnienie slotu.</p>}
        {ready && !working && !status.can_stop && <p>DevStack zatrzymuje tylko własny proces po potwierdzeniu wolnego slotu. Serwer uruchomiony ręcznie zatrzymasz w jego oknie w Windows.</p>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
      </CardContent>
    </Card>
  </div>
}
