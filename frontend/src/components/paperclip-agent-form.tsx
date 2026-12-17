import { useState } from 'react'
import { ChevronLeft, ChevronRight, Plus } from 'lucide-react'
import { adapterName, labelOf, message, methodName, outcomes, useDraftModels, type Admin, type Agent, type Company, type Scope } from '@/lib/paperclip-admin'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { NativeSelect } from './ui/native-select'
import { Textarea } from './ui/textarea'
import { DialogClose, DialogFooter } from './ui/dialog'
import { Combobox, ComboboxContent, ComboboxEmpty, ComboboxInput, ComboboxItem, ComboboxList } from './ui/combobox'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'
import { Editor } from './paperclip-controls'
import { PaperclipAgentSetup } from './paperclip-agent-setup'
import { AddConnection } from './paperclip-connections'

const steps = ['Podstawowe informacje', 'Dostawca i model', 'Środowisko wykonawcze', 'Instrukcje i ustawienia', 'Podsumowanie']
type Props = { admin: Admin; company: Company; scope: Scope; launcher?: string; agent?: Agent; runtime?: boolean; close: () => void
  localName?: string; rememberName?: (value: string) => void }
export function AgentForm({ admin, company: initialCompany, scope, launcher, localName, rememberName, agent, runtime, close }: Props) {
  const [company] = useState(initialCompany)
  const [step, setStep] = useState(runtime ? 1 : 0)
  const [id] = useState(() => agent?.id ?? crypto.randomUUID())
  const [name, setName] = useState(agent?.name ?? '')
  const [role, setRole] = useState(agent?.role ?? (scope.agents.length ? 'general' : 'ceo'))
  const [title, setTitle] = useState(agent?.title ?? '')
  const [manager, setManager] = useState(agent?.manager ?? '')
  const [adapter, setAdapter] = useState(launcher ? 'llama-' + launcher : 'codex')
  const [processName, renameProcess] = useState(localName ?? scope.localModels?.find(m => m.id === launcher)?.name ?? '')
  const [model, setModel] = useState(agent?.model ?? '')
  const [effort, setEffort] = useState('')
  const [budget, setBudget] = useState(String(agent?.budget ?? 0))
  const [instructions, setInstructions] = useState('')
  const [add, setAdd] = useState(false)
  const [error, setError] = useState('')
  const [dirty, setDirty] = useState(false)
  const [recovery, setRecovery] = useState('')
  const saved = scope.agents.find(a => a.id === id && a.owner)
  const dynamic = runtime && agent?.mode === 'responsible_user'
  const local = scope.localModels?.find(m => 'llama-' + m.id === adapter)
  const bound = adapter.startsWith('llama-')
  const qwen = adapter === 'qwen' || bound
  const held = !qwen && adapter !== 'codex'
  const inventory = useDraftModels(admin.csrf, company.id, held ? adapter : undefined)
  const models = held ? inventory.models : scope.models
  const matchesDraft = (c: { draftAdapters?: string[]; provider: string }) =>
    c.draftAdapters?.includes(adapter) && (!['pi_local', 'opencode_local'].includes(adapter) || model.startsWith(c.provider + '/'))
  const [method, setMethod] = useState('')
  const choices = held ? scope.providers.filter(matchesDraft) : []
  const accounts = scope.connections.filter(c => held ? matchesDraft(c) : c.available)
  const methods = [...new Set([...choices, ...accounts].map(c => c.method))]
  const authMethod = methods.includes(method) ? method : methods.includes('subscription') ? 'subscription' : methods[0]
  const draftMethods = held ? choices.filter(p => p.method === authMethod) : undefined
  const eligible = held ? accounts.filter(c => c.method === authMethod) : accounts
  const [connection, setConnection] = useState(() => dynamic ? 'default' : eligible.find(c => c.id === agent?.connection)?.revision ?? '')
  const selected = eligible.find(c => c.revision === connection)
  const parent = scope.agents.find(a => a.id === manager)
  const allowed = held ? scope.draftAdapters?.includes(adapter) : qwen ? scope.adapters.includes('process') && (!bound || !!local) :
    scope.native && scope.adapters.includes('paperclip_runner')
  const profiles = <>
    <option value="codex">OpenAI · Codex Runner · Native</option>
    {scope.adapters.includes('process') && (scope.localModels?.length ? <optgroup label="llama.cpp · Process">
      {scope.localModels.map(m => <option key={m.id} value={'llama-' + m.id}>{m.name} · Process</option>)}
    </optgroup> : scope.localModels ? <option disabled>Dodaj launcher w llama.cpp</option> : <option value="qwen">Qwen · Process</option>)}
    {bound && (!local || !scope.adapters.includes('process')) && <option disabled value={adapter}>Model niedostępny</option>}
    {!!scope.draftAdapters?.length && <optgroup label="Szkic w Paperclip · bez uruchamiania">
      {scope.draftAdapters.map(a => <option key={a} value={a}>{adapterName(a)} · szkic ({a})</option>)}
    </optgroup>}
    {scope.adapters.filter(a => !['paperclip_runner', 'process'].includes(a) && !scope.draftAdapters?.includes(a)).map(a =>
      <option key={a} disabled>{a} · tylko Paperclip</option>)}
  </>
  function changeAdapter(next: string) {
    setAdapter(next)
    renameProcess(scope.localModels?.find(m => 'llama-' + m.id === next)?.name ?? '')
    setMethod('')
    setConnection('')
    setModel('')
    setEffort('')
    setError('')
  }
  const editing = !!agent && !runtime
  const confirm = agent ? true : step === 4
  const basic = qwen ? !bound || (!!local && !!processName.trim() && allowed) : !!name.trim() && scope.roles.includes(role) && (!manager || !!parent) &&
    (held || /^\d+$/.test(budget) && Number(budget) <= 2147483647)
  const keepDefault = dynamic && connection === 'default'
  const runnerDraft = scope.runnerDrafts?.includes(adapter)
  const configured = held ? !!models && (models.length ? models.includes(model) : !runnerDraft && !model) && (!connection || !!selected) :
    qwen || ((!!selected || !!keepDefault) && scope.models.includes(model))
  const stale = admin.error || admin.scopeError || (initialCompany.revision !== company.revision ||
    !admin.overview?.groups.includes('agents') || initialCompany.status !== 'active' ? 'stale' : '')
  const valid = editing ? basic : (runtime ? configured && allowed : basic && (step < 1 || configured) && (step < 2 || allowed))
  const agentName = bound ? processName.trim() : qwen ? 'Qwen' : name.trim()
  const summary = [
    ['Organizacja', company.name], ['Agent', agentName], ['Rola', qwen ? 'general' : role],
    ...(!qwen && title && !runtime ? [['Stanowisko', title]] : []),
    ...(!qwen && parent && !runtime ? [['Przełożony', parent.name]] : []),
    ['Adapter', held ? adapterName(adapter) : bound ? 'llama.cpp · Process' : qwen ? 'Qwen Process' : 'OpenAI · Codex'], ['Model', local ? local.model : qwen ? 'Qwen' : model || 'Do wyboru'],
    ['Połączenie', qwen ? 'Lokalne' : selected ? methodName(selected.method) + ' · ' + labelOf(selected) : 'Do wyboru w Paperclip'],
    ['Środowisko', held ? 'Nieprzypisane · szkic' : qwen ? 'Local · Process' : 'DevStack Native'],
    ...(!runtime ? [['Heartbeat', 'Bez harmonogramu'], ['Budżet miesięczny', held ? 'Do ustawienia w Paperclip' : qwen || budget === '0' ? 'Bez limitu' : budget + ' centów']] : []),
    ...(!qwen && effort ? [['Rozumowanie', effort]] : []),
  ]
  async function save() {
    if (!confirm || !valid || stale || admin.pending) return
    const base = { agent: id, name: agentName, role, title: title.trim(), manager: manager || null, budget: held ? 0 : Number(budget) }
    const body = agent ? (runtime ? { action: 'runtime', agent: id, revision: agent.revision, connection: keepDefault ? null : connection, model } :
      { action: 'agent-edit', ...base, revision: agent.revision }) :
      held ? { action: 'agent-draft', ...base, adapter, connection: connection || null, model } :
      bound ? { action: 'llama', launcher: local!.id, name: agentName } :
      qwen ? { action: 'qwen' } : { action: 'agent-create', ...base, connection, model, effort, instructions }
    const result = await admin.submit(body, company)
    if (!agent && !held && !qwen && ['draft', 'unconfirmed'].includes(result.state)) {
      setRecovery(result.state)
      admin.setNotice('')
    } else if (outcomes.includes(result.state) || ['unconfirmed', 'failed', 'approval_missing', 'conflict'].includes(result.state)) close()
    else setError(message(result.state))
  }
  if (recovery === 'finish' && saved) return <PaperclipAgentSetup csrf={admin.csrf} company={company}
    agent={saved} instructions={instructions.trim()} refresh={admin.refresh} close={close} />
  if (recovery) return <Editor title="Sprawdź zapis agenta" context={company.name + ' · ' + agentName} close={close}>
    <PanelMessage>{saved?.draft ? message('draft') : saved ? 'Agent jest na liście. Sprawdź jego aktualny stan.' : message(recovery)}</PanelMessage>
    {instructions.trim() && <>
      <p>Instrukcje są wysyłane dopiero przy zatrudnieniu. Zachowaj je przed zamknięciem okna i sprawdź ich zapis w Paperclip.</p>
      <Textarea readOnly aria-label="Instrukcje z formularza" rows={4} value={instructions} />
    </>}
    <DialogFooter>
      <Button variant="outline" onClick={close}>Wróć do listy</Button>
      {saved?.draft && !stale ? <Button onClick={() => setRecovery('finish')}>Dokończ konfigurację</Button> :
        <Button onClick={admin.refreshScope}>Sprawdź stan</Button>}
    </DialogFooter>
  </Editor>
  return <Editor title={runtime ? 'Model i połączenie' : editing ? 'Edytuj agenta' : 'Dodaj agenta'}
    context={company.name + (agent ? ' · ' + agent.name : ' · Krok ' + (step + 1) + ' z 5')} dirty={dirty} close={close} busy={admin.pending}>
    {!agent && <>
      <div className="flex gap-1" aria-hidden>{steps.map((text, i) => <span key={text} className={'h-1 flex-1 rounded-full ' +
        (i <= step ? 'bg-primary' : 'bg-secondary')} />)}</div>
      <h3 aria-live="polite" className="font-semibold">{steps[step]}</h3>
    </>}
    <div key={step} onChange={() => setDirty(true)} className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3">
      {step === 0 && !agent && <label className="grid min-w-0 gap-1">Profil agenta
        <NativeSelect value={adapter} onChange={e => changeAdapter(e.target.value)}>{profiles}</NativeSelect>
      </label>}
      {step === 0 && bound && <>
        {launcher && <label className="grid gap-1">Organizacja Paperclip
          <NativeSelect value={company.id} onChange={event => { rememberName?.(processName); admin.select(event.target.value) }}>
            {admin.overview?.companies.filter(c => c.owned && c.status === 'active').map(c =>
              <option key={c.id} value={c.id}>{c.name} · {c.prefix}</option>)}
          </NativeSelect>
        </label>}
        {local && allowed ? <>
          <label className="grid gap-1">Nazwa agenta<Input value={processName} maxLength={80} onChange={e => renameProcess(e.target.value)} /></label>
          <PanelMessage>llama.cpp · {local.model} · Process · rola general</PanelMessage>
        </> : <PanelMessage error>Brak launchera lub obsługi Process. Sprawdź listę modeli w llama.cpp.</PanelMessage>}
      </>}
      {step === 0 && qwen && !bound && <PanelMessage>Stały profil Qwen · rola general · bez przełożonego.</PanelMessage>}
      {step === 0 && !qwen && <>
        <label className="grid gap-1">Nazwa agenta<Input maxLength={160} value={name} onChange={e => setName(e.target.value)} /></label>
        <div className="grid min-w-0 gap-3 sm:grid-cols-2">
          <label className="grid min-w-0 gap-1">Rola<NativeSelect value={role} onChange={e => setRole(e.target.value)}>
            {scope.roles.map(r => <option key={r} value={r}>{r.toUpperCase()}</option>)}
          </NativeSelect></label>
          <label className="grid min-w-0 gap-1">Stanowisko<Input maxLength={160} value={title} onChange={e => setTitle(e.target.value)} /></label>
        </div>
        <label className="grid min-w-0 gap-1">Przełożony
          <NativeSelect value={manager} onChange={e => setManager(e.target.value)}>
            <option value="">Bez przełożonego</option>
            {scope.agents.filter(a => a.id !== id && !a.draft && !['pending_approval', 'terminated', 'rejected', 'deleting'].includes(a.lifecycle))
              .map(a => <option key={a.id} value={a.id}>{a.name} · {a.role}</option>)}
          </NativeSelect>
        </label>
      </>}
      {step === 1 && <>
        {!runtime && <label className="grid min-w-0 gap-1">Adapter
          <NativeSelect value={adapter} onChange={e => changeAdapter(e.target.value)}>{profiles}</NativeSelect>
        </label>}
        {local ? <PanelMessage>Model lokalny · {local.model}. Agent sprawdzi ten identyfikator przed pracą. Logowanie do dostawcy nie jest potrzebne.</PanelMessage> :
          qwen ? <PanelMessage>Ta ścieżka używa stałego profilu Qwen, roli general i nazwy Qwen. Dane Codex z pierwszego kroku pozostaną bez zmian po powrocie.</PanelMessage> : <>
          {!held && <>
          <label className="grid min-w-0 gap-1">Subskrypcja OpenAI
            <NativeSelect value={keepDefault ? 'default' : selected?.revision ?? ''} onChange={e => setConnection(e.target.value)}>
              <option value="">Wybierz połączenie</option>
              {dynamic && <option value="default">Domyślne użytkownika · zachowaj</option>}
              {eligible.map(c => <option key={c.revision} value={c.revision}>{labelOf(c)}</option>)}
            </NativeSelect>
          </label>
          {!eligible.length && <PanelMessage>Brak aktywnej subskrypcji. Native nie obsługuje API Key.</PanelMessage>}
          <Button type="button" className="w-fit" variant="outline" onClick={() => setAdd(true)}><Plus />Dodaj połączenie</Button>
          </>}
          {add && <AddConnection admin={admin} scope={scope} company={company} subscriptionOnly={!held} draftMethods={draftMethods} close={() => setAdd(false)} />}
          {!!models?.length && <div className="grid min-w-0 gap-1"><span>Model</span>
            <Combobox key={adapter} items={models} value={model || null} onValueChange={value => {
              setDirty(true); setModel(value ?? '')
              if (held && ['pi_local', 'opencode_local'].includes(adapter)) setConnection('')
            }}>
              <ComboboxInput aria-label="Model" placeholder="Wyszukaj model" triggerLabel="Pokaż modele" />
              <ComboboxContent><ComboboxEmpty>Brak pasujących modeli</ComboboxEmpty>
                <ComboboxList>{item => <ComboboxItem key={item} value={item}>{item}</ComboboxItem>}</ComboboxList>
              </ComboboxContent>
            </Combobox>
          </div>}
          {held ? <>
            {!models && (inventory.failed ? <><PanelMessage error>Nie udało się pobrać modeli.</PanelMessage>
              <Button variant="outline" onClick={inventory.refresh}>Pobierz ponownie</Button></> :
              <PanelMessage>Pobieranie modeli…</PanelMessage>)}
            {models?.length === 0 && <>
              <PanelMessage error={runnerDraft}>Paperclip nie zwrócił modeli. {runnerDraft ?
                'Runner wymaga wybrania modelu. Odśwież katalog przed zapisem.' : 'Możesz zapisać szkic bez modelu.'}</PanelMessage>
              <Button variant="outline" onClick={inventory.refresh}>Odśwież katalog modeli</Button>
            </>}
            {!!methods.length && <label className="grid min-w-0 gap-1">Metoda autoryzacji
              <NativeSelect value={authMethod} onChange={e => { setMethod(e.target.value); setConnection('') }}>
                {methods.map(value => <option key={value} value={value}>{methodName(value)}</option>)}
              </NativeSelect>
            </label>}
            <label className="grid min-w-0 gap-1">Połączenie AI
              <NativeSelect value={connection} onChange={e => setConnection(e.target.value)}>
                <option value="">Uzupełnię w Paperclip</option>
                {connection && !selected && <option value={connection} disabled>Połączenie niedostępne</option>}
                {eligible.map(c => <option key={c.revision} value={c.revision}>{labelOf(c)}</option>)}
              </NativeSelect>
            </label>
            {!!draftMethods?.length &&
              <Button variant="outline" onClick={() => setAdd(true)}><Plus />Dodaj połączenie</Button>}
            <PanelMessage>{selected ? 'Połączenie zapisze się w szkicu. Paperclip sprawdzi dostęp przy zatrudnieniu.' :
              'Szkic bez połączenia wymaga uzupełnienia w Paperclip.'}</PanelMessage>
          </> : !scope.models.length && <PanelMessage error>Nie potwierdzono katalogu modeli Codex.</PanelMessage>}
          {!agent && !held && !!scope.efforts.length && <label className="grid gap-1">Poziom rozumowania
            <NativeSelect value={effort} onChange={e => setEffort(e.target.value)}>
              <option value="">Domyślny</option>{scope.efforts.map(v => <option key={v}>{v}</option>)}
            </NativeSelect>
          </label>}
          {runtime && <PanelMessage>Po zapisie Paperclip może ponownie sprawdzić gotowość agenta w Native.</PanelMessage>}
        </>}
      </>}
      {step === 2 && held && <>
        <p>{adapterName(adapter)} · {adapter}</p>
        <StateBadge>Szkic w Paperclip</StateBadge>
        <p>Ten adapter nie ma potwierdzonej obsługi w DevStack Native. Szkic pozostanie wstrzymany bez przypisanego środowiska. Wybór wykonawcy i kwalifikacja wymagają osobnej konfiguracji w Paperclip.</p>
      </>}
      {step === 2 && !held && <>
        <p className="font-medium">{local ? 'Local · llama.cpp Process' : qwen ? 'Local · Qwen Process' : 'DevStack Native · Paperclip Runner'}</p>
        <div><StateBadge ready={allowed}>{!allowed ? 'Brak zgodnego środowiska' : qwen ? 'Oddzielna ścieżka Process' : 'Organizacja podłączona · Codex zgodny'}</StateBadge></div>
        <PanelMessage>{qwen ? 'DevStack sprawdzi lokalny kanał Process. Ta operacja nie uruchamia serwera llama.cpp.' :
          allowed ? 'Logowanie może odbywać się w Local. Kwalifikacja i praca pozostają w Native.' :
            'Sprawdź podłączenie organizacji do Native. DevStack nie przełączy wykonawcy na Local.'}</PanelMessage>
      </>}
      {step === 3 && held && <PanelMessage>Instrukcje i budżet ustaw w Paperclip. Sprawdź limit po zatrudnieniu, zanim dopuścisz pracę. Harmonogram i wybudzanie szkicu są wyłączone.</PanelMessage>}
      {step === 3 && !qwen && !held && <label className="grid gap-1">Instrukcje agenta
        <Textarea value={instructions} maxLength={3000} rows={5} onChange={e => setInstructions(e.target.value)}
          placeholder="Pozostaw puste, aby użyć instrukcji Paperclip" />
      </label>}
      {(step === 3 || editing) && !qwen && !held && <details>
        <summary className="cursor-pointer py-2 font-medium">Ustawienia zaawansowane</summary>
        <label className="grid gap-1">Budżet miesięczny w centach (0 bez limitu)
          <Input type="number" min={0} step={1} value={budget} onChange={e => setBudget(e.target.value)} /></label>
        {!editing && <p className="mt-2 text-muted-foreground">Heartbeat bez harmonogramu. Wybudzanie na żądanie. Uprawnieniami i interakcjami zarządza Paperclip.</p>}
      </details>}
      {step === 3 && qwen && <PanelMessage>Process działa na żądanie, bez harmonogramu i konta dostawcy. Przed przydzieleniem zadania uruchom model w zakładce llama.cpp.</PanelMessage>}
      {step === 4 && <>
        <dl className="grid min-w-0 gap-1 text-xs sm:text-sm">{summary.map(([key, value]) => <div key={key} className="grid min-w-0 grid-cols-[minmax(0,40%)_minmax(0,1fr)] gap-2">
          <dt className="text-muted-foreground">{key}</dt><dd className="font-medium">{value}</dd></div>)}</dl>
        {!qwen && !held && instructions && <details><summary className="cursor-pointer">Instrukcje</summary><p className="whitespace-pre-wrap">{instructions}</p></details>}
        <p>Agent nie uzyska dostępu do plików ani usług projektu. Pierwszy agent może zostać domyślnym.</p>
        <PanelMessage>{held ? 'Zapiszesz tylko szkic. Bez zatrudnienia, kwalifikacji i uruchamiania zadań.' : company.approval ? 'Organizacja wymaga zatwierdzenia zatrudnienia.' :
          'Paperclip przygotuje i zakwalifikuje agenta. Nie powstanie zadanie.'}</PanelMessage>
      </>}
      {stale && <PanelMessage error>{message(stale)}</PanelMessage>}
      {admin.scopeError && <Button variant="outline" onClick={admin.refreshScope}>Odśwież dane</Button>}
      {error && <PanelMessage error>{error}</PanelMessage>}
    </div>
    <DialogFooter className={step === 4 ? "sticky -bottom-4 -mx-4 -mb-4 border-t bg-card p-3" : undefined}>
      <DialogClose render={<Button disabled={admin.pending} variant="ghost" />}>Anuluj</DialogClose>
      {!agent && step > 0 && <Button disabled={admin.pending} variant="outline" onClick={() => setStep(step - 1)}><ChevronLeft />Wstecz</Button>}
      {confirm ? <Button disabled={admin.pending || !valid || !!stale} onClick={() => void save()}>
        {admin.pending ? 'Zapisywanie…' : agent ? 'Zapisz' : held ? 'Zapisz szkic' : company.approval ? 'Wyślij do zatwierdzenia' : 'Utwórz agenta'}
      </Button> : <Button disabled={!valid} onClick={() => setStep(step + 1)}>Dalej<ChevronRight /></Button>}
    </DialogFooter>
  </Editor>
}
