import { useEffect, useRef, useState, type DragEvent } from 'react'
import { Cpu, FileTerminal, Play, Plus, RefreshCw, Square, Trash2, Upload } from 'lucide-react'
import { PageHeader } from './page-header'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { NativeSelect } from './ui/native-select'
import { DialogFooter } from './ui/dialog'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'
import { Confirm, Editor, Section } from './paperclip-controls'
import { request, runOperation } from '@/lib/api'
import type { LocalModel } from '@/lib/paperclip-admin'

type Launcher = LocalModel & { entry: string; valid: boolean }
type Candidate = { entry: string; revision: string; script: string; sha: string; name: string; model: string }
type Status = {
  state: string; models?: string[]; last_ready?: number; can_start?: boolean; can_stop?: boolean
  reason?: string; slots?: { total: number; busy: number }; launcher_id?: string
  launchers?: Launcher[]; candidates?: Candidate[]; catalog_error?: boolean
}
const labels: Record<string, string> = {
  checking: 'Sprawdzanie połączenia…', loading: 'Ładowanie modelu',
  offline: 'Wyłączony lub niedostępny', unknown: 'Stan niepotwierdzony', error: 'Błąd odczytu stanu',
}
const path = '/api/qwen'
const folder = 'C:\\AI\\launcher'

export function LlamaView({ csrf, addAgent }: { csrf: string; addAgent: (id: string) => void }) {
  const [status, setStatus] = useState<Status>({ state: 'checking' })
  const [pending, setPending] = useState(false)
  const [revision, refresh] = useState(0)
  const [error, setError] = useState('')
  const [editor, setEditor] = useState(false)
  const [draft, setDraft] = useState<Candidate>()
  const [confirmation, confirm] = useState<Launcher | 'stop'>()
  const [drag, setDrag] = useState(false)
  const file = useRef<HTMLInputElement>(null)
  const lock = useRef(false)
  const reading = useRef(0)
  useEffect(() => {
    if (pending) return
    const controller = new AbortController()
    let timer: number
    async function read() {
      let delay = 3000
      try {
        const value = await request<Status>('GET', path, undefined, undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(9000)]))
        if (value.state === 'checking' || value.state === 'loading') delay = 1000
        if (!controller.signal.aborted) setStatus(value)
      } catch {
        if (!controller.signal.aborted) setStatus({ state: 'error' })
      }
      if (!controller.signal.aborted) timer = window.setTimeout(read, delay)
    }
    function resume() {
      if (!document.hidden) refresh(n => n + 1)
    }
    window.addEventListener('focus', resume)
    window.addEventListener('pageshow', resume)
    document.addEventListener('visibilitychange', resume)
    void read()
    return () => {
      controller.abort(); window.clearTimeout(timer)
      window.removeEventListener('focus', resume)
      window.removeEventListener('pageshow', resume)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [pending, revision])

  const ready = status.state === 'ready' && !!status.models?.length
  const working = ready && !!status.slots?.busy
  const rows = status.launchers ?? []
  const candidates = (status.candidates ?? []).filter(c => !rows.some(r => r.entry.toLowerCase() === c.entry.toLowerCase()))
  const fresh = draft && candidates.some(c => c.revision === draft.revision)
  function close() {
    reading.current++
    setEditor(false); setDraft(undefined); setError(''); confirm(undefined)
  }
  async function pick(files: FileList | null) {
    if (pending) return
    const ticket = ++reading.current
    setEditor(true); setDraft(undefined); setError('')
    const item = files?.length === 1 && files[0]
    if (!item || !/\.cmd$/i.test(item.name) || item.size > 65536) {
      setError('Wybierz jeden plik .cmd do 64 KB.')
      return
    }
    try {
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', await item.arrayBuffer()))
      if (ticket !== reading.current) return
      const hash = Array.from(digest, n => n.toString(16).padStart(2, '0')).join('')
      const sameName = (entry: string) => entry.toLowerCase() === item.name.toLowerCase()
      const match = candidates.find(c => sameName(c.entry) && c.sha === hash)
      if (match) setDraft(match)
      else setError(rows.some(r => sameName(r.entry)) ? 'Ten plik jest już na liście. Aby zmienić wpis, usuń go i dodaj ponownie.' :
        'Brak zgodnego pliku w ' + folder + '. Sprawdź lokalizację, zawartość i odśwież listę.')
    } catch { setError('Nie udało się odczytać pliku. Wybierz launcher z listy.') }
  }
  function drop(e: DragEvent) {
    e.preventDefault(); e.stopPropagation(); setDrag(false)
    void pick(e.dataTransfer.files)
  }
  async function change(action: 'add' | 'remove' | 'start' | 'stop', id?: string) {
    if (lock.current || (action === 'add' && !fresh)) return
    lock.current = true
    setPending(true); setError('')
    try {
      const payload = action === 'add' ? { action, revision: draft!.revision, name: draft!.name.trim(), model: draft!.model.trim() }
        : action === 'stop' ? { action } : { action, id }
      const result = await runOperation(path, csrf, payload, {
        title: { add: 'Dodawanie launchera', remove: 'Usuwanie wpisu', start: 'Uruchamianie llama.cpp', stop: 'Zatrzymywanie llama.cpp' }[action],
        onError: reason => setError(reason instanceof Error ? reason.message : 'Nie potwierdzono operacji.'),
      })
      if (result !== undefined) {
        close()
        setStatus(previous => ({ ...previous, state: 'checking', can_start: false, can_stop: false }))
      } else {
        if (action === 'start') setError('Nie potwierdzono startu. Sprawdź konsolę Windows przed kolejną próbą.')
        confirm(undefined)
      }
    } finally { lock.current = false; setPending(false) }
  }
  const dropZone = <button type="button" className={'flex min-h-20 w-full flex-wrap items-center justify-center gap-2 rounded-lg border border-dashed px-3 py-4 text-sm transition-colors hover:bg-muted ' +
    (drag ? 'border-primary bg-muted' : 'text-muted-foreground')} disabled={pending}
    onDragOver={e => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)} onDrop={drop}
    onClick={() => file.current?.click()}><Upload className="size-4" />Przeciągnij .cmd lub wybierz plik</button>
  return <div className="min-w-0 space-y-3" onDragOver={e => e.preventDefault()} onDrop={drop}>
    <input ref={file} hidden type="file" accept=".cmd" onChange={event => {
      void pick(event.target.files); event.target.value = ''
    }} />
    <PageHeader title="llama.cpp" actions={<Button type="button" variant="outline" size="sm" disabled={pending}
      onClick={() => refresh(n => n + 1)}><RefreshCw />Odśwież</Button>} />
    <Section title="Serwer lokalny" action={status.can_stop && !working && <Button variant="outline" size="sm"
      disabled={pending} onClick={() => confirm('stop')}><Square />Zatrzymaj serwer</Button>}>
      <div role="status" className="flex flex-wrap items-center gap-2">
        <StateBadge ready={ready}>{working ? 'W trakcie pracy' : ready ? 'Gotowy' : labels[status.state] ?? labels.unknown}</StateBadge>
        {ready && <span className="font-medium">{status.models!.join(', ')}</span>}
        {ready && status.slots && <span>Zajęte sloty · {status.slots.busy} / {status.slots.total}</span>}
      </div>
      <p className="text-muted-foreground">Ostatnia dostępność · {status.last_ready ? new Date(status.last_ready * 1000).toLocaleString('pl-PL') : 'Brak odczytu'}</p>
      {status.reason === 'unconfigured' && <PanelMessage>Brak konfiguracji lokalnego serwera llama.cpp.</PanelMessage>}
      {status.reason === 'windows_busy' && status.state === 'unknown' &&
        <PanelMessage>Serwer nie odpowiada. W Windows nadal działa proces llama-server lub port 9931 jest zajęty. Sprawdź konsolę Windows.</PanelMessage>}
      {working && <PanelMessage>Trwa generowanie odpowiedzi. Zatrzymanie będzie dostępne po zwolnieniu slotu.</PanelMessage>}
      {ready && !working && <p className="text-muted-foreground">{status.can_stop ? 'Przed zmianą modelu zatrzymaj serwer.' :
        'DevStack zatrzymuje tylko własny proces po potwierdzeniu wolnego slotu. Ręcznie uruchomiony serwer zatrzymasz w Windows.'}</p>}
    </Section>
    <Section title="Modele lokalne" action={<Button size="sm" disabled={pending || status.catalog_error}
      onClick={() => { setError(''); setEditor(true); refresh(n => n + 1) }}><Plus />Dodaj launcher</Button>}>
      {status.catalog_error && <PanelMessage error>Nie można potwierdzić zapisanej listy.</PanelMessage>}
      {error && !editor && <PanelMessage error>{error}</PanelMessage>}
      {rows.length ? <ul className="divide-y">{rows.map(row => {
        const loaded = ready && status.models?.includes(row.model)
        const loading = status.state === 'loading' && status.launcher_id === row.id
        return <li key={row.id} className="flex min-w-0 flex-wrap items-center gap-3 py-3">
          <div className="flex min-w-0 flex-1 basis-52 items-center gap-3">
            <div className="hidden size-10 shrink-0 place-items-center rounded-lg border bg-muted/50 sm:grid"><Cpu className="size-5" /></div>
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2"><strong>{row.name}</strong>
                {(loaded || loading) && <StateBadge ready={!!loaded}>{loaded ? 'Załadowany' : 'Ładowanie'}</StateBadge>}</div>
              <p className="text-xs text-muted-foreground">{row.model !== row.name && <>{row.model} · </>}{row.entry}</p>
              {!row.valid && <p className="text-xs text-destructive">Brak pliku lub zmiana zawartości. Sprawdź pliki i dodaj wpis ponownie.</p>}
            </div>
          </div>
          <div className="grid w-full min-w-0 grid-cols-[1fr_auto] gap-2 sm:flex sm:w-auto sm:flex-wrap">
            <Button className="col-span-2 min-h-10" size="sm" disabled={pending || !status.can_start || !row.valid}
              onClick={() => void change('start', row.id)}><Play />Uruchom</Button>
            <Button className="min-h-10" variant="outline" size="sm" disabled={pending || !row.valid}
              onClick={() => addAgent(row.id)}>Dodaj do Paperclip</Button>
            <Button className="size-10" size="icon" title="Usuń wpis" aria-label={'Usuń ' + row.name} variant="ghost"
              disabled={pending} onClick={() => confirm(row)}><Trash2 /></Button>
          </div>
        </li>
      })}</ul> : status.launchers && !status.catalog_error && <p>Dodaj pierwszy launcher z folderu <code>{folder}</code>.</p>}
      {!editor && !status.catalog_error && dropZone}
    </Section>
    {editor && <Editor title="Dodaj launcher" context={folder} close={close} busy={pending}>
      {dropZone}
      <label className="grid gap-1">Launcher na komputerze
        <NativeSelect value={draft?.revision ?? ''} disabled={pending} onChange={e => {
          reading.current++; setDraft(candidates.find(c => c.revision === e.target.value)); setError('')
        }}>
          <option value="">Wybierz plik .cmd</option>
          {candidates.map(c => <option key={c.revision} value={c.revision}>{c.entry}</option>)}
        </NativeSelect>
      </label>
      <p className="text-xs text-muted-foreground wrap-anywhere">Launcher z {folder} powinien uruchamiać C:\AI\llama.cpp\llama-server.exe na 127.0.0.1:9931 bezpośrednio lub przez Windows PowerShell.</p>
      {!candidates.length && <PanelMessage>Brak nowych zgodnych launcherów. Sprawdź pliki w {folder}.</PanelMessage>}
      {draft && <>
        <p className="text-xs text-muted-foreground wrap-anywhere"><FileTerminal className="mr-1 inline size-4" />{folder + '\\' + draft.entry}
          {draft.script && <><br />{'C:\\AI\\' + draft.script}</>}</p>
        <label className="grid gap-1">Nazwa modelu<Input maxLength={80} disabled={pending} value={draft.name}
          onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
        <label className="grid gap-1">Identyfikator modelu llama.cpp<Input disabled={pending} value={draft.model}
          maxLength={160} placeholder="Alias lub nazwa pliku GGUF" onChange={e => setDraft({ ...draft, model: e.target.value })} /></label>
        <p className="text-xs text-muted-foreground">Process porówna ten identyfikator z działającym modelem. Dodawaj tylko zaufane skrypty. Uruchomienie wykona je w Windows na Twoim koncie.</p>
        {!fresh && <PanelMessage error>Pliki uległy zmianie. Wybierz launcher ponownie.</PanelMessage>}
      </>}
      {error && <PanelMessage error>{error}</PanelMessage>}
      <DialogFooter><Button variant="outline" disabled={pending} onClick={close}>Anuluj</Button>
        <Button disabled={pending || !fresh || !draft?.model.trim() || !draft?.name.trim()} onClick={() => void change('add')}>Dodaj do listy</Button></DialogFooter>
    </Editor>}
    {confirmation && <Confirm close={close} busy={pending} danger title={confirmation === 'stop' ? 'Zatrzymać serwer llama.cpp?' : 'Usunąć launcher z listy?'}
      label={confirmation === 'stop' ? 'Zatrzymaj' : 'Usuń wpis'} confirm={() => void (confirmation === 'stop' ? change('stop') : change('remove', confirmation.id))}>
      {confirmation === 'stop' ? 'Lokalne modele będą niedostępne do ponownego uruchomienia.' :
        <>{confirmation.name} zniknie z listy DevStack. Pliki, działający serwer i agenci Paperclip pozostaną bez zmian.</>}
    </Confirm>}
  </div>
}
