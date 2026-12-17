import { useEffect, useRef, useState } from 'react'
import { ExternalLink, UserRoundPlus } from 'lucide-react'
import { request } from '@/lib/api'
import { isPaperclipProjectId, paperclipPanelUrl } from '@/lib/paperclip-panel'
import { Button } from './ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { NativeSelect, NativeSelectOption } from './ui/native-select'

type Company = { id: string; name: string; prefix: string; revision: string }
type Directory = { state: string; companies?: Company[] }
const outcomes = {
  added: 'Dodano agenta Qwen. Sprawdź jego gotowość i ustawienia w Paperclip.',
  approval: 'Wniosek o dodanie Qwen czeka na zatwierdzenie w Paperclip.',
  existing: 'Agent Qwen jest już w tej organizacji. Jego ustawienia znajdziesz w Paperclip.',
  offline: 'Brak połączenia z Paperclip. Sprawdź listę agentów przed ponowieniem.',
  stale: 'Dane organizacji zmieniły się lub organizacja jest wstrzymana. Sprawdź jej stan w Paperclip i odśwież listę.',
  unsupported: 'Dodanie Qwen jest niedostępne. Sprawdź prawa właściciela organizacji, środowisko Local i obsługę Process w Paperclip.',
  conflict: 'Konflikt konfiguracji. Sprawdź istniejących agentów w Paperclip.',
  unconfirmed: 'Nie potwierdzono dodania Qwen. Przed ponowieniem sprawdź agentów i oczekujące zgody w Paperclip.',
}
type Outcome = keyof typeof outcomes

function directory(reply: Directory): Company[] | string {
  if (reply.state === 'connect') return 'Połącz konto właściciela Paperclip w ustawieniach udostępniania projektu.'
  if (reply.state === 'denied') return 'Brak uprawnień do odczytu organizacji Paperclip.'
  const rows = reply.companies
  if (reply.state !== 'ready' || !Array.isArray(rows) || !rows.every(row =>
    isPaperclipProjectId(row?.id) && typeof row.name === 'string' && row.name.trim() &&
    typeof row.prefix === 'string' && /^[a-zA-Z0-9_-]{1,48}$/.test(row.prefix) &&
    typeof row.revision === 'string' && /^[a-f0-9]{64}$/.test(row.revision)
  ) || new Set(rows.map(row => row.id)).size !== rows.length) return 'Nie potwierdzono listy organizacji Paperclip.'
  return rows.length ? rows : 'Brak dostępnych organizacji. Utwórz organizację w Paperclip.'
}

export function QwenPaperclip({ csrf }: { csrf: string }) {
  const trigger = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  const [companies, setCompanies] = useState<Company[] | string>()
  const [company, setCompany] = useState<Company>()
  const [pending, setPending] = useState(false)
  const [outcome, setOutcome] = useState<Outcome>()
  const [revision, setRevision] = useState(0)
  function refresh() {
    setCompanies(undefined)
    setCompany(undefined)
    setOutcome(undefined)
    setRevision(n => n + 1)
  }
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    void request<Directory>('GET', '/api/paperclip/admin/projects', undefined, undefined,
      AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]))
      .then(reply => { if (!controller.signal.aborted) setCompanies(directory(reply)) })
      .catch(error => {
        if (!controller.signal.aborted) setCompanies(error?.status === 403
          ? 'Wymagane logowanie hasłem administratora.' : 'Nie udało się odczytać listy organizacji Paperclip.')
      })
    return () => controller.abort()
  }, [open, revision])

  async function add() {
    if (!company || pending || outcome) return
    setPending(true)
    try {
      const reply = await request<{ state: Outcome }>('POST', '/api/paperclip/admin/add-qwen', csrf,
        { company: company.id, company_revision: company.revision }, AbortSignal.timeout(60000))
      setOutcome(Object.keys(reply).length === 1 && typeof reply.state === 'string' &&
        Object.hasOwn(outcomes, reply.state) ? reply.state : 'unconfirmed')
    } catch {
      setOutcome('unconfirmed')
    } finally { setPending(false) }
  }

  const confirmed = outcome === 'added' || outcome === 'existing' || outcome === 'approval'
  const target = company && outcome !== 'stale'
    ? paperclipPanelUrl + company.prefix + (outcome === 'approval' ? '/approvals/pending' : '/agents/all')
    : paperclipPanelUrl
  return <>
    <Button ref={trigger} type="button" size="sm" variant="outline" aria-haspopup="dialog"
      onClick={() => { refresh(); setOpen(true) }}><UserRoundPlus />Dodaj Qwen w Paperclip</Button>
    <Dialog open={open} onOpenChange={next => { if (!pending) setOpen(next) }}>
      <DialogContent finalFocus={trigger}>
        <DialogHeader>
          <DialogTitle>Dodaj Qwen w Paperclip</DialogTitle>
          <DialogDescription>Dodanie agenta nie uruchamia modelu ani zadań i nie zmienia dostępu do projektów.</DialogDescription>
        </DialogHeader>
        {!companies && <p role="status">Pobieranie organizacji…</p>}
        {typeof companies === 'string' && <p role="alert">{companies}</p>}
        {Array.isArray(companies) && !outcome && <label className="grid min-w-0 gap-1">
          Organizacja
          <NativeSelect value={company?.id ?? ''} disabled={pending}
            onChange={event => setCompany(companies.find(row => row.id === event.target.value))}>
            <NativeSelectOption value="">Wybierz organizację</NativeSelectOption>
            {companies.map(row => <NativeSelectOption key={row.id} value={row.id}>{row.name} · {row.prefix}</NativeSelectOption>)}
          </NativeSelect>
        </label>}
        {company && <p className="min-w-0 wrap-anywhere">
          {outcome ? 'Organizacja' : 'Dodajesz Qwen do organizacji'} <strong>{company.name} · {company.prefix}</strong>
        </p>}
        {outcome && <p role={confirmed ? 'status' : 'alert'}>{outcomes[outcome]}</p>}
        {(outcome || typeof companies === 'string') && <a className="inline-flex min-h-11 w-fit items-center gap-1 underline"
          href={target} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-4" />Otwórz Paperclip</a>}
        <DialogFooter>
          <DialogClose render={<Button type="button" variant="outline" className="min-h-11" disabled={pending} />}>
            {outcome || typeof companies === 'string' ? 'Zamknij' : 'Anuluj'}
          </DialogClose>
          {(outcome === 'stale' || typeof companies === 'string') && <Button type="button" className="min-h-11"
            onClick={refresh}>Odśwież listę</Button>}
          {Array.isArray(companies) && !outcome && <Button type="button" className="min-h-11" disabled={!company || pending}
            onClick={() => void add()}>{pending ? 'Dodawanie…' : 'Potwierdź dodanie'}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>
}
