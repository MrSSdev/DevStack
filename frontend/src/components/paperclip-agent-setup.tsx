import { useCallback, useEffect, useRef, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'
import { request } from '@/lib/api'
import { agentDrafts, agentSetupPreview, agentSetupState, nativeDirectory, paperclipPanelUrl,
  type AgentDraft, type AgentSetupPreview, type AgentSetupState, type NativeOrganization, type SubscriptionChoice } from '@/lib/paperclip-panel'
import { PanelMessage } from './ai-panel/panel-state'
import { Button } from './ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { NativeSelect, NativeSelectOption } from './ui/native-select'

type SetupRequest = { company: string } & (
  { action: 'list' } | { action: 'preview'; agent: string } |
  { action: 'finish'; agent: string; target: string; revision: string } | { action: 'status'; agent: string; target: string }
)

function setupRequest(csrf: string, body: SetupRequest, signal: AbortSignal) {
  return request('POST', '/api/paperclip/admin/agent-setup', csrf, body, signal)
}

const messages = {
  ready: 'Paperclip potwierdził gotowość agenta.',
  preparing: 'Paperclip przygotowuje agenta.',
  verifying: 'Paperclip sprawdza model i środowisko agenta.',
  approval: 'Zatrudnienie czeka na zatwierdzenie w Paperclip.',
  approval_missing: 'Paperclip oczekuje zatwierdzenia, ale nie potwierdził utworzenia wniosku. Sprawdź stan ponownie. Nie twórz drugiego agenta.',
  failed: 'Konfiguracja agenta nie powiodła się. Sprawdź szczegóły w Paperclip.',
  paused: 'Agent jest wstrzymany w Paperclip.',
  draft: 'Agent nadal jest szkicem. Sprawdź jego ustawienia w Paperclip.',
  unconfirmed: 'Nie udało się potwierdzić stanu agenta.',
  conflict: 'Ustawienia agenta są inne niż w podglądzie. Sprawdź je w Paperclip.',
  unsupported: 'Tego szkicu nie można dokończyć w DevStack. Sprawdź ustawienia Codexa w Paperclip.',
  connection: 'Brak zgodnej subskrypcji OpenAI. Sprawdź połączenia w Paperclip.',
  blocked: 'Dokończenie konfiguracji jest zablokowane. Sprawdź dostęp lokalny i połączenie organizacji.',
  denied: 'Brak uprawnień do konfiguracji agenta w Paperclip.',
  offline: 'Brak połączenia z Paperclip.',
  stale: 'Dane zmieniły się. Odśwież listę i ponownie sprawdź ustawienia.',
  busy: 'Paperclip jest zajęty. Sprawdź stan po zakończeniu bieżącej operacji.',
}
type Selection = { company: NativeOrganization; agent: AgentDraft; choice: SubscriptionChoice; model: string }
type Progress = { selection: Selection; state: AgentSetupState | 'saving' | 'checking'; remaining: number }
const subscriptions = { shared: 'współdzielona', delegated: 'osobista', responsible_user: 'domyślna użytkownika' }
const subscription = (choice: SubscriptionChoice) => choice.label + ' · ' + subscriptions[choice.mode]

function agentLink(company: NativeOrganization, agent: AgentDraft) {
  return <a className="inline-flex min-h-11 items-center gap-2 underline" target="_blank" rel="noopener noreferrer"
    href={paperclipPanelUrl + encodeURIComponent(company.prefix) + '/agents/' + agent.id}>
    <ExternalLink className="size-4 shrink-0" />Otwórz agenta w Paperclip
  </a>
}

function loadFailure(error: unknown) {
  return error && typeof error === 'object' && 'status' in error && error.status === 403 ? 'denied' : 'unconfirmed'
}

function SetupForm({ csrf, finish }: { csrf: string; finish: (selection: Selection) => void }) {
  const [companies, setCompanies] = useState<NativeOrganization[]>()
  const [company, setCompany] = useState<NativeOrganization>()
  const [drafts, setDrafts] = useState<AgentDraft[]>()
  const [agent, setAgent] = useState<AgentDraft>()
  const [preview, setPreview] = useState<AgentSetupPreview>()
  const [target, setTarget] = useState('')
  const [problem, setProblem] = useState<string>()
  const [confirm, setConfirm] = useState(false)
  const cancel = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
    async function read() {
      if (!company) {
        const directory = nativeDirectory(await request('GET', '/api/paperclip/admin/organizations', undefined, undefined, signal))
        if (controller.signal.aborted) return
        if (directory.state === 'ready' && !directory.localOnly) {
          setCompanies(directory.companies.filter(row => row.active && row.source !== 'none'))
        } else setProblem(directory.state === 'denied' ? messages.denied : 'Nie potwierdzono listy organizacji Paperclip.')
        return
      }
      const body: SetupRequest = agent ? { action: 'preview', company: company.id, agent: agent.id } : { action: 'list', company: company.id }
      const reply = await setupRequest(csrf, body, signal)
      if (controller.signal.aborted) return
      if (!agent) {
        const rows = agentDrafts(reply)
        if (rows) return setDrafts(rows)
      } else {
        const result = agentSetupPreview(reply, agent)
        if (result) return setPreview(result)
      }
      const state = agentSetupState(reply)
      setProblem(['ready', 'approval', 'preparing', 'verifying'].includes(state) ? messages.unconfirmed : messages[state])
    }
    void read().catch(error => { if (!controller.signal.aborted) setProblem(messages[loadFailure(error)]) })
    return () => controller.abort()
  }, [company, agent, csrf])

  function chooseAgent(row?: AgentDraft) {
    setAgent(row)
    setPreview(undefined)
    setTarget('')
    setProblem(undefined)
  }
  const choice = preview?.choices.length === 1 ? preview.choices[0] : preview?.choices.find(row => row.target === target)
  return <>
    {!!companies?.length && <label className="grid min-w-0 gap-1">Organizacja
      <NativeSelect value={company?.id ?? ''} onChange={event => {
        setCompany(companies.find(row => row.id === event.target.value))
        setDrafts(undefined)
        chooseAgent()
      }}>
        <NativeSelectOption value="">Wybierz organizację</NativeSelectOption>
        {companies.map(row => <NativeSelectOption key={row.id} value={row.id}>{row.name} · {row.prefix}</NativeSelectOption>)}
      </NativeSelect>
    </label>}
    {!!drafts?.length && <label className="grid min-w-0 gap-1">Szkic agenta
      <NativeSelect value={agent?.id ?? ''} onChange={event => chooseAgent(drafts.find(row => row.id === event.target.value))}>
        <NativeSelectOption value="">Wybierz szkic</NativeSelectOption>
        {drafts.map(row => <NativeSelectOption key={row.id} value={row.id}>{row.name} · {row.role}</NativeSelectOption>)}
      </NativeSelect>
    </label>}
    {problem ? <PanelMessage error>{problem}</PanelMessage> :
      !companies || (company && !drafts) || (agent && !preview) ? <PanelMessage>Pobieranie danych z Paperclip…</PanelMessage> :
      !companies.length ? <PanelMessage>Najpierw podłącz aktywną organizację do DevStack Native.</PanelMessage> :
      drafts?.length === 0 && <PanelMessage>Brak szkiców agentów do dokończenia w tej organizacji.</PanelMessage>}
    {preview && company && agent && <>
      <p className="wrap-anywhere">Model <strong>{preview.model}</strong></p>
      {preview.choices.length > 1 ? <label className="grid min-w-0 gap-1">Subskrypcja OpenAI
        <NativeSelect value={target} onChange={event => setTarget(event.target.value)}>
          <NativeSelectOption value="">Wybierz subskrypcję</NativeSelectOption>
          {preview.choices.map(row => <NativeSelectOption key={row.target} value={row.target}>{subscription(row)}</NativeSelectOption>)}
        </NativeSelect>
      </label> : choice && <p className="wrap-anywhere">{preview.bound ? 'Przypisana subskrypcja' : 'Subskrypcja OpenAI'} · {subscription(choice)}</p>}
      <Button type="button" className="min-h-11" aria-haspopup="dialog" disabled={!choice}
        onClick={() => setConfirm(true)}>Sprawdź i potwierdź</Button>
      {choice && <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent initialFocus={cancel}>
          <DialogHeader>
            <DialogTitle>Dokończyć konfigurację agenta?</DialogTitle>
            <DialogDescription>Przed potwierdzeniem zamknij wszystkie karty edycji tego szkicu w Paperclip.</DialogDescription>
          </DialogHeader>
          <dl className="min-w-0 space-y-1 wrap-anywhere">
            {[['Organizacja', company.name + ' · ' + company.prefix], ['Agent', agent.name], ['Rola', agent.role],
              ['Model', preview.model], ['Subskrypcja OpenAI', subscription(choice)]].map(([key, value]) =>
              <div key={key}><dt className="text-xs text-muted-foreground">{key}</dt><dd>{value}</dd></div>)}
          </dl>
          {choice.mode === 'responsible_user' && <p>Paperclip stosuje domyślne połączenie osoby odpowiedzialnej.
            Przy zmianie tego ustawienia może użyć innego konta.</p>}
          <p>Paperclip może przypisać subskrypcję agentowi i ustawić go jako domyślnego, jeśli nikt nie był wcześniej wybrany.
            Po zatrudnieniu sprawdzi gotowość agenta w DevStack Native.
            Ta operacja nie przyznaje dostępu do projektów i nie tworzy zadań.</p>
          <p>{preview.approval ? 'Organizacja wymaga zatwierdzenia zatrudnienia w Paperclip. DevStack nie zatwierdzi go za Ciebie.' :
            'Organizacja nie wymaga dodatkowego zatwierdzenia zatrudnienia.'}</p>
          <DialogFooter>
            <DialogClose render={<Button ref={cancel} type="button" variant="outline" className="min-h-11" />}>Anuluj</DialogClose>
            <Button type="button" className="min-h-11" onClick={() => finish({ company, agent, choice, model: preview.model })}>
              {preview.approval ? 'Wyślij do zatwierdzenia' : 'Potwierdź zatrudnienie'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>}
    </>}
    {company && agent && <div>{agentLink(company, agent)}</div>}
  </>
}

export function PaperclipAgentSetup({ csrf }: { csrf: string }) {
  const [open, setOpen] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [progress, setProgress] = useState<Progress>()
  const pending = useRef(false)
  const perform = useCallback(async (selection: Selection, action: 'finish' | 'status', remaining: number) => {
    if (pending.current) return
    pending.current = true
    setProgress({ selection, state: action === 'finish' ? 'saving' : 'checking', remaining })
    const { company, agent, choice } = selection
    const identity = { company: company.id, agent: agent.id, target: choice.target }
    const body: SetupRequest = action === 'finish' ? { action, ...identity, revision: choice.revision } : { action, ...identity }
    try {
      const reply = await setupRequest(csrf, body, AbortSignal.timeout(action === 'finish' ? 30000 : 12000))
      setProgress({ selection, state: agentSetupState(reply), remaining })
    } catch (error) {
      setProgress({ selection, state: loadFailure(error), remaining })
    } finally { pending.current = false }
  }, [csrf])

  // Only an explicit confirmation can write. Even a lost response leads to status reads.
  useEffect(() => {
    if (!open || !progress?.remaining || !['preparing', 'verifying', 'unconfirmed', 'approval_missing'].includes(progress.state)) return
    const timer = setTimeout(() => void perform(progress.selection, 'status', progress.remaining - 1), 2000)
    return () => clearTimeout(timer)
  }, [open, progress, perform])

  const selection = progress?.selection
  const busy = progress?.state === 'saving' || progress?.state === 'checking'
  return <details className="text-sm" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="min-h-10 cursor-pointer py-2 font-medium">Dokończ konfigurację agenta</summary>
    {open && <section aria-label="Dokończ konfigurację agenta" className="min-w-0 max-w-prose space-y-2 pb-2">
      {progress && selection ? <>
        <p className="wrap-anywhere">{selection.company.name} · {selection.company.prefix} · <strong>{selection.agent.name}</strong>
          {' · '}{selection.agent.role} · {selection.model} · {subscription(selection.choice)}</p>
        <PanelMessage error={!busy && !['ready', 'approval', 'verifying', 'preparing'].includes(progress.state)}>
          {progress.state === 'saving' ? 'Zapisywanie konfiguracji…' :
            progress.state === 'checking' ? 'Sprawdzanie stanu…' : messages[progress.state]}
        </PanelMessage>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" className="min-h-11" disabled={busy}
            onClick={() => void perform(selection, 'status', 0)}>Sprawdź stan</Button>
          {agentLink(selection.company, selection.agent)}
        </div>
        <Button type="button" variant="ghost" className="min-h-11" disabled={busy}
          onClick={() => setProgress(undefined)}>Wróć do szkiców</Button>
      </> : <>
        <div className="flex items-center justify-between gap-2">
          <p className="text-muted-foreground">Dokończ zapisany w Paperclip szkic z Codexem i subskrypcją OpenAI.</p>
          <Button type="button" variant="outline" size="icon" className="size-11" aria-label="Odśwież szkice"
            onClick={() => setRefresh(value => value + 1)}><RefreshCw /></Button>
        </div>
        <SetupForm key={refresh} csrf={csrf} finish={selection => void perform(selection, 'finish', 3)} />
      </>}
    </section>}
  </details>
}
