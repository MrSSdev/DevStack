import { useCallback, useEffect, useRef, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { request } from '@/lib/api'
import { agentSetupPreview, agentSetupState, paperclipPanelUrl,
  type AgentDraft, type AgentSetupPreview, type AgentSetupState, type SubscriptionChoice } from '@/lib/paperclip-panel'
import type { Company } from '@/lib/paperclip-admin'
import { PanelMessage } from './ai-panel/panel-state'
import { Button } from './ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { NativeSelect, NativeSelectOption } from './ui/native-select'

type SetupRequest = { company: string } & (
  { action: 'list' } | { action: 'preview'; agent: string } |
  { action: 'finish'; agent: string; target: string; revision: string; instructions?: string } | { action: 'status'; agent: string; target: string }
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
type Selection = { company: Company; agent: AgentDraft; choice: SubscriptionChoice; model: string }
type Progress = { selection: Selection; state: AgentSetupState | 'saving' | 'checking'; remaining: number }
const subscriptions = { shared: 'współdzielona', delegated: 'osobista', responsible_user: 'domyślna użytkownika' }
const subscription = (choice: SubscriptionChoice) => choice.label + ' · ' + subscriptions[choice.mode]

function agentLink(company: Company, agent: AgentDraft) {
  return <a className="inline-flex min-h-11 items-center gap-2 underline" target="_blank" rel="noopener noreferrer"
    href={paperclipPanelUrl + encodeURIComponent(company.prefix) + '/agents/' + agent.id}>
    <ExternalLink className="size-4 shrink-0" />Otwórz agenta w Paperclip
  </a>
}

function loadFailure(error: unknown) {
  return error && typeof error === 'object' && 'status' in error && error.status === 403 ? 'denied' : 'unconfirmed'
}

export function PaperclipAgentSetup({ csrf, company, agent, close, refresh, instructions }: {
  csrf: string; company: Company; agent: AgentDraft; close: () => void; refresh: () => void; instructions?: string
}) {
  const [preview, setPreview] = useState<AgentSetupPreview>()
  const [target, setTarget] = useState('')
  const [problem, setProblem] = useState('')
  const cancel = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const controller = new AbortController()
    void setupRequest(csrf, { action: 'preview', company: company.id, agent: agent.id },
      AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])).then(reply => {
      if (controller.signal.aborted) return
      const result = agentSetupPreview(reply, agent)
      if (result) setPreview(result)
      else setProblem(messages[agentSetupState(reply)])
    }).catch(e => { if (!controller.signal.aborted) setProblem(messages[loadFailure(e)]) })
    return () => controller.abort()
  }, [csrf, company.id, agent])
  const choice = preview?.choices.length === 1 ? preview.choices[0] : preview?.choices.find(c => c.target === target)
  const [progress, setProgress] = useState<Progress>()
  const pending = useRef(false)
  const perform = useCallback(async (selection: Selection, action: 'finish' | 'status', remaining: number) => {
    if (pending.current) return
    pending.current = true
    setProgress({ selection, state: action === 'finish' ? 'saving' : 'checking', remaining })
    const { company, agent, choice } = selection
    const identity = { company: company.id, agent: agent.id, target: choice.target }
    const body: SetupRequest = action === 'finish' ? { action, ...identity, revision: choice.revision, ...(instructions ? { instructions } : {}) } : { action, ...identity }
    try {
      const reply = await setupRequest(csrf, body, AbortSignal.timeout(action === 'finish' ? 30000 : 12000))
      setProgress({ selection, state: agentSetupState(reply), remaining })
    } catch (error) {
      setProgress({ selection, state: loadFailure(error), remaining })
    } finally { pending.current = false }
  }, [csrf, instructions])

  // Only an explicit confirmation can write. Even a lost response leads to status reads.
  useEffect(() => {
    if (!progress?.remaining || !['preparing', 'verifying', 'unconfirmed', 'approval_missing'].includes(progress.state)) return
    const timer = setTimeout(() => void perform(progress.selection, 'status', progress.remaining - 1), 2000)
    return () => clearTimeout(timer)
  }, [progress, perform])

  const selection = progress?.selection
  const busy = progress?.state === 'saving' || progress?.state === 'checking'
  function done() { if (!busy) { if (progress) refresh(); close() } }
  return <Dialog open onOpenChange={open => { if (!open) done() }}>
    <DialogContent initialFocus={cancel} className="grid-cols-[minmax(0,1fr)] wrap-anywhere">
      <DialogHeader>
        <DialogTitle>Dokończ konfigurację agenta</DialogTitle>
        <DialogDescription>{company.name} · {agent.name} · {agent.role}</DialogDescription>
      </DialogHeader>
      {progress && selection ? <>
        <p>{selection.model} · {subscription(selection.choice)}</p>
        <PanelMessage error={!busy && !['ready', 'approval', 'verifying', 'preparing'].includes(progress.state)}>
          {progress.state === 'saving' ? 'Zapisywanie konfiguracji…' :
            progress.state === 'checking' ? 'Sprawdzanie stanu…' : messages[progress.state]}
        </PanelMessage>
        <Button type="button" variant="outline" disabled={busy} onClick={() => void perform(selection, 'status', 0)}>Sprawdź stan</Button>
      </> : problem ? <PanelMessage error>{problem}</PanelMessage> : !preview ? <PanelMessage>Pobieranie szkicu…</PanelMessage> : <>
        <p>Codex · {preview.model} · DevStack Native</p>
        {preview.choices.length > 1 ? <label className="grid min-w-0 gap-1">Subskrypcja OpenAI
          <NativeSelect value={target} onChange={event => setTarget(event.target.value)}>
            <NativeSelectOption value="">Wybierz subskrypcję</NativeSelectOption>
            {preview.choices.map(row => <NativeSelectOption key={row.target} value={row.target}>{subscription(row)}</NativeSelectOption>)}
          </NativeSelect>
        </label> : choice && <p>{preview.bound ? 'Przypisana subskrypcja' : 'Subskrypcja OpenAI'} · {subscription(choice)}</p>}
        {choice?.mode === 'responsible_user' && <p>Paperclip stosuje domyślne połączenie osoby odpowiedzialnej. Przy zmianie tego ustawienia może użyć innego konta.</p>}
        <p>Zamknij inne karty edycji szkicu. Paperclip może przypisać subskrypcję i ustawić pierwszego agenta jako domyślnego.
          Ta operacja nie przyznaje dostępu do projektów i nie tworzy zadań.</p>
        {instructions && <details><summary className="cursor-pointer">Instrukcje z przerwanego formularza</summary>
          <p className="whitespace-pre-wrap">{instructions}</p></details>}
        {preview.approval && <p>Organizacja wymaga zatwierdzenia zatrudnienia.</p>}
      </>}
      {agentLink(company, agent)}
      <DialogFooter>
        <DialogClose render={<Button ref={cancel} type="button" variant="outline" disabled={busy} />}>{progress ? 'Zamknij' : 'Anuluj'}</DialogClose>
        {!progress && preview && choice && <Button onClick={() => void perform({ company, agent, choice, model: preview.model }, 'finish', 3)}>
          {preview.approval ? 'Wyślij do zatwierdzenia' : 'Potwierdź zatrudnienie'}
        </Button>}
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
