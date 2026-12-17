import { useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { request } from '@/lib/api'
import { nativeDirectory, nativeOrganizationAction, nativeOrganizationOutcome,
  type NativeDirectory, type NativeOrganization } from '@/lib/paperclip-panel'
import { Button } from './ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'

const problems = {
  connect: 'Połącz konto właściciela Paperclip w ustawieniach udostępniania projektu.',
  denied: 'Brak wymaganych uprawnień do organizacji Paperclip.',
  blocked: 'Zarządzanie organizacjami DevStack Native jest zablokowane.',
  offline: 'Brak połączenia z Paperclip.',
  unconfirmed: 'Nie udało się potwierdzić stanu organizacji. Sprawdź listę przed ponowieniem.',
  stale: 'Dane organizacji lub ustawienia DevStack Native zmieniły się. Sprawdź aktualną listę.',
  mapped: 'Organizacja ma powiązany projekt. Sprawdź powiązania w DevStack Tools.',
  busy: 'Nie można teraz zmienić połączenia. Sprawdź sesje i spróbuj ponownie po ich zakończeniu.',
}
const status = {
  none: 'Niepodłączona', manual: 'Podłączona ręcznie', project: 'Przez projekt', default: 'Domyślna',
}

export function PaperclipOrganizations({ csrf }: { csrf: string }) {
  const [open, setOpen] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [directory, setDirectory] = useState<NativeDirectory>()
  const [selected, setSelected] = useState<NativeOrganization>()
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState<{ text: string; error: boolean }>()
  const cancel = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open || pending) return
    const controller = new AbortController()
    void request('GET', '/api/paperclip/admin/organizations', undefined, undefined,
      AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]))
      .then(reply => { if (!controller.signal.aborted) setDirectory(nativeDirectory(reply)) })
      .catch(error => {
        if (!controller.signal.aborted) setDirectory({ state: error?.status === 403 ? 'denied' : 'unconfirmed' })
      })
    return () => controller.abort()
  }, [open, pending, refresh])

  const action = selected && nativeOrganizationAction(selected)
  const attaching = action === 'attach'
  async function confirm() {
    if (pending || !action || !selected || directory?.state !== 'ready' || !directory.companies.includes(selected)) return
    setPending(true)
    setSelected(undefined)
    setDirectory(undefined)
    setNotice(undefined)
    try {
      const reply = await request('POST', '/api/paperclip/admin/organizations', csrf, {
        action, company: selected.id, company_revision: selected.revision, revision: directory.revision,
      }, AbortSignal.timeout(30000))
      const outcome = nativeOrganizationOutcome(reply)
      setNotice(outcome === 'confirmed'
        ? { text: `${attaching ? 'Podłączono' : 'Odłączono'} ${selected.name} · ${selected.prefix}.`, error: false }
        : { text: problems[outcome], error: true })
    } catch (error) {
      setNotice({ text: error && typeof error === 'object' && 'status' in error && error.status === 403
        ? problems.denied : problems.unconfirmed, error: true })
    } finally {
      setPending(false)
      setRefresh(value => value + 1)
    }
  }

  return <details className="text-sm" onToggle={event => {
    setOpen(event.currentTarget.open)
    setDirectory(undefined)
    setSelected(undefined)
    setNotice(undefined)
  }}>
    <summary className="min-h-10 cursor-pointer py-2 font-medium">Organizacje DevStack Native</summary>
    {open && <section aria-label="Organizacje DevStack Native" className="min-w-0 space-y-2 pb-2">
      <div className="flex items-center justify-between gap-2">
        <p className="text-muted-foreground">Chat i test gotowości bez dostępu do plików projektu.</p>
        <Button type="button" variant="outline" size="icon" className="size-10" aria-label="Odśwież organizacje"
          disabled={!directory || pending} onClick={() => {
            setNotice(undefined)
            setDirectory(undefined)
            setRefresh(value => value + 1)
          }}><RefreshCw /></Button>
      </div>
      {notice && (!directory || directory.state === 'ready' || notice.text !== problems[directory.state]) &&
        <PanelMessage error={notice.error}>{notice.text}</PanelMessage>}
      {directory?.state === 'ready' && directory.localOnly &&
        <PanelMessage>Nie potwierdzono katalogu Paperclip. Widoczne są tylko lokalne połączenia.
          Jeśli nie rozpoznajesz organizacji, poczekaj na przywrócenie połączenia i odśwież listę.</PanelMessage>}
      {!directory ? <PanelMessage>{pending ? 'Zapisywanie zmiany…' : 'Pobieranie organizacji…'}</PanelMessage> :
        directory.state !== 'ready' ? <PanelMessage error>{problems[directory.state]}</PanelMessage> :
        !directory.companies.length ? <PanelMessage>{directory.localOnly ? 'Brak lokalnych połączeń.' :
          'Brak dostępnych organizacji. Utwórz organizację w Paperclip.'}</PanelMessage> :
        <ul className="divide-y rounded-lg border bg-card px-3">
          {directory.companies.map(row => {
            const change = nativeOrganizationAction(row)
            const label = change === 'attach' ? 'Podłącz' : 'Odłącz'
            return <li key={row.id} className="flex min-w-0 items-center justify-between gap-2 py-2">
              <div className="min-w-0 space-y-1">
                <p className="font-medium wrap-anywhere">{row.name} · {row.prefix}</p>
                <div className="flex flex-wrap items-center gap-1 wrap-anywhere">
                  <StateBadge ready={row.active && row.source !== 'none'}>{status[row.source]}</StateBadge>
                  {!row.active && <StateBadge>{directory.localOnly
                    ? 'Status niepotwierdzony' : 'Nieaktywna lub niedostępna'}</StateBadge>}
                  {row.mapped && row.source !== 'default' &&
                    <span className="text-xs text-muted-foreground">Aby odłączyć, najpierw usuń powiązania w kartach projektów.</span>}
                </div>
              </div>
              {change && <Button type="button" size="sm" variant="outline" className="min-h-11"
                aria-haspopup="dialog" aria-label={`${label} ${row.name} · ${row.prefix}`}
                onClick={() => { setNotice(undefined); setSelected(row) }}>{label}</Button>}
            </li>
          })}
        </ul>}
      <Dialog open={!!selected} onOpenChange={next => { if (!next) setSelected(undefined) }}>
        <DialogContent initialFocus={cancel}>
          <DialogHeader>
            <DialogTitle>{attaching ? 'Podłączyć organizację do DevStack Native?' : 'Odłączyć organizację od DevStack Native?'}</DialogTitle>
            <DialogDescription>
              <strong className="text-foreground">{selected?.name} · {selected?.prefix}</strong>{' '}
              {attaching ? 'Organizacja będzie mogła korzystać z Chatu i testu gotowości w DevStack Native. Podłączenie nie daje dostępu do plików projektu, nie aktywuje agenta i nie zmienia kreatora Paperclip.' :
                'Organizacja straci dostęp do Chatu i testu gotowości w DevStack Native. Jej agenci i dane pozostaną w Paperclip.'}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <DialogClose render={<Button ref={cancel} type="button" variant="outline" className="min-h-11" />}>Anuluj</DialogClose>
            <Button type="button" variant={attaching ? 'default' : 'destructive'} className="min-h-11" disabled={pending}
              onClick={() => void confirm()}>{attaching ? 'Potwierdź podłączenie' : 'Potwierdź odłączenie'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>}
  </details>
}
