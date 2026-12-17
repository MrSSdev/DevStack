import { useState } from 'react'
import { Plus } from 'lucide-react'
import { adapterName, companyUrl, methodName, type Admin, type Agent, type Company, type Scope } from '@/lib/paperclip-admin'
import { Button } from './ui/button'
import { DialogClose } from './ui/dialog'
import { Input } from './ui/input'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'
import { Actions, Confirm, Editor, Section } from './paperclip-controls'
import { PaperclipAgentSetup } from './paperclip-agent-setup'
import { AgentForm } from './paperclip-agent-form'

const lifecycle: Record<string, string> = {
  pending_approval: 'Oczekuje na zatwierdzenie', preparing: 'Przygotowanie', verifying: 'Kwalifikacja',
  paused: 'Wstrzymany', pausing: 'Wstrzymywanie', ready: 'Gotowy', terminated: 'Zakończony', rejected: 'Odrzucony',
  resuming: 'Wznawianie', terminating: 'Kończenie', cleaning_up: 'Porządkowanie',
}
const status: Record<string, string> = { idle: 'Bezczynny', active: 'Aktywny', running: 'Pracuje', error: 'Błąd wykonania',
  paused: 'Wstrzymany', pending_approval: 'Oczekuje', terminated: 'Zakończony' }
const decisions = {
  'agent-delete': ['Usuń agenta', 'Paperclip usunie agenta. Tej operacji nie można cofnąć.'],
  pause: ['Wstrzymaj', 'Paperclip może przerwać bieżącą pracę agenta.'],
  resume: ['Wznów', 'Agent będzie mógł odbierać pracę z kolejki Paperclip.'],
  approve: ['Zatwierdź zatrudnienie', 'Paperclip przygotuje agenta i sprawdzi jego gotowość. Dostęp do projektów pozostaje bez zmian.'],
  retry: ['Ponów kwalifikację', 'Paperclip ponowi etap przygotowania lub weryfikacji. Nie ponowi zadania.'],
}
type Mode = keyof typeof decisions | 'edit' | 'runtime' | 'setup' | 'details'
const qualification = (a: Agent) => a.draft ? 'Szkic' : a.failed ? 'Błąd kwalifikacji' : lifecycle[a.lifecycle] ?? 'Niepotwierdzona'
function account(scope: Scope, a: Agent) {
  return a.mode === 'responsible_user' ? 'Domyślne użytkownika' : scope.connections.find(c => c.id === a.connection)?.name
}

export function Agents({ admin, company, scope, launcher, clearLauncher, localName, rememberName }: {
  admin: Admin; company: Company; scope: Scope; launcher?: string; clearLauncher: () => void
  localName?: string; rememberName: (value: string) => void
}) {
  const [query, search] = useState('')
  const [create, setCreate] = useState(false)
  const [selection, select] = useState<{ row: Agent; mode: Mode }>()
  const [page, setPage] = useState(0)
  const enabled = !admin.error && !admin.scopeError && admin.overview?.groups.includes('agents') && company.status === 'active'
  const compatible = enabled && admin.overview?.groups.includes('connections')
  const rows = scope.agents.filter(a => [a.name, a.role, a.model].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const start = Math.min(page, Math.max(0, Math.ceil(rows.length / 10) - 1)) * 10
  const close = () => select(undefined)
  const row = selection?.row
  const decision = selection && Object.hasOwn(decisions, selection.mode) ? decisions[selection.mode as keyof typeof decisions] : null
  return <Section title="Agenci" context={company.name} refresh={admin.refreshScope} action={
    <Button size="sm" className="min-h-10" disabled={!enabled || admin.pending} onClick={() => setCreate(true)}><Plus />Dodaj agenta</Button>}>
    {!enabled && <PanelMessage error>Nie potwierdzono możliwości zarządzania agentami.</PanelMessage>}
    {enabled && !scope.agents.length && <PanelMessage>Brak agentów. Wybierz „Dodaj agenta”, aby utworzyć pierwszego.</PanelMessage>}
    {(scope.agents.length > 8 || query) && <Input type="search" aria-label="Szukaj agentów" placeholder="Nazwa, rola lub model"
      value={query} onChange={e => { search(e.target.value); setPage(0) }} />}
    {!rows.length && query && <PanelMessage>Brak wyników.</PanelMessage>}
    <ul className="divide-y">{rows.slice(start, start + 10).map(a => {
      const open = (mode: Mode) => () => select({ row: a, mode })
      const managed = enabled && a.owner
      const harness = a.harness ?? a.adapter
      const held = a.draft && scope.draftAdapters?.includes(harness)
      const supported = managed && compatible && (a.codex || ['Qwen Process', 'llama.cpp Process'].includes(a.adapter))
      const editable = managed && a.codex && !a.draft && ['ready', 'paused'].includes(a.lifecycle)
      const last = scope.runs.find(r => r.agent === a.id)
      return <li key={a.id} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 py-2 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)_auto]">
        <div className="min-w-0"><p className="line-clamp-2 font-medium" title={a.name}>{a.name}</p>
          <p className="text-xs text-muted-foreground">{a.role.toUpperCase()} · {a.environment || (held ? 'Bez przypisanego środowiska' : 'Środowisko domyślne')}</p></div>
        <div className="col-start-1 min-w-0 lg:col-auto"><p>{a.provider === 'codex' ? 'OpenAI · Codex' : held ? adapterName(harness) : a.provider ?? a.adapter}{a.model && a.adapter !== 'Qwen Process' && ' · ' + a.model}</p>
          <p className="text-xs text-muted-foreground">{methodName(a.method)} {account(scope, a)}</p></div>
        <div className="col-start-1 min-w-0 space-y-1 lg:col-auto">
          <StateBadge ready={!a.failed && a.lifecycle === 'ready'}>{qualification(a)}</StateBadge>
          {!a.draft && <p className="text-xs text-muted-foreground">{status[a.status] ?? a.status}
            {last?.status === 'failed' && a.status !== 'error' && ' · Ostatnie wykonanie nieudane'}
            {last?.workspaceError && ' · Błąd weryfikacji workspace (#276)'}</p>}
        </div>
        <div className="col-start-2 row-start-1 lg:col-auto lg:row-auto"><Actions label={a.name} items={[
          { name: 'Szczegóły', run: open('details') },
          managed && compatible && a.draft && a.adapter === 'paperclip_runner' && a.provider === 'codex' &&
            { name: 'Dokończ konfigurację', run: open('setup') },
          editable && { name: 'Edytuj', run: open('edit') },
          editable && compatible && { name: 'Model i połączenie', run: open('runtime') },
          supported && a.lifecycle === 'pending_approval' && { name: 'Zatwierdź zatrudnienie', run: open('approve') },
          supported && a.codex && a.failed && ['preparing', 'verifying'].includes(a.lifecycle) && { name: 'Ponów kwalifikację', run: open('retry') },
          supported && a.lifecycle === 'ready' && { name: 'Wstrzymaj', run: open('pause') },
          supported && !a.draft && a.lifecycle === 'paused' && !a.failed && { name: 'Wznów', run: open('resume') },
          { name: held ? 'Otwórz szkic w Paperclip' : 'Otwórz w Paperclip', href: companyUrl(company) + 'agents/' + a.id },
          managed && !a.failed && ['paused', 'terminated'].includes(a.status) && ['paused', 'terminated'].includes(a.lifecycle) &&
            { name: 'Usuń agenta', danger: true, run: open('agent-delete') },
        ]} /></div>
      </li>
    })}</ul>
    {rows.length > 10 && <div className="flex flex-wrap items-center justify-between gap-2">
      <Button variant="outline" disabled={!start} onClick={() => setPage(start / 10 - 1)}>Poprzednia</Button>
      <span>{start + 1}–{Math.min(start + 10, rows.length)} z {rows.length}</span>
      <Button variant="outline" disabled={start + 10 >= rows.length} onClick={() => setPage(start / 10 + 1)}>Następna</Button>
    </div>}
    {(create || launcher) && <AgentForm admin={admin} company={company} scope={scope} launcher={launcher}
      localName={launcher ? localName : undefined} rememberName={rememberName}
      close={() => { setCreate(false); clearLauncher() }} />}
    {row && selection.mode === 'setup' && <PaperclipAgentSetup csrf={admin.csrf} company={company} agent={row} close={close} refresh={admin.refresh} />}
    {row && (selection.mode === 'runtime' || selection.mode === 'edit') &&
      <AgentForm admin={admin} company={company} scope={scope} agent={row} runtime={selection.mode === 'runtime'} close={close} />}
    {row && selection.mode === 'details' && <Editor title={row.name} context={company.name} close={close}>
      <p>{row.role} · {row.title || 'Bez stanowiska'}</p>
      <p>Przełożony · {scope.agents.find(a => a.id === row.manager)?.name ?? '—'}</p>
      <p>{row.adapter} · {row.model} · {row.environment || 'Domyślne'}</p>
      <p>Połączenie · {account(scope, row) || '—'} · {methodName(row.method)}</p>
      <p>Kwalifikacja · {qualification(row)} · Stan pracy · {status[row.status] ?? row.status}</p>
      {row.draft && scope.draftAdapters?.includes(row.harness ?? row.adapter) && <PanelMessage>Szkic czeka na konfigurację w Paperclip. Sprawdź środowisko, połączenie i budżet przed dopuszczeniem pracy.</PanelMessage>}
      {row.status === 'error' && <PanelMessage>Błąd ostatniego wykonania nie rozstrzyga o kwalifikacji. Historia zadania jest dostępna w Paperclip.</PanelMessage>}
      <DialogClose render={<Button variant="outline" />}>Zamknij</DialogClose>
    </Editor>}
    {row && decision && <Confirm title={decision[0] + '?'} label={decision[0]} danger={selection.mode === 'agent-delete'}
      busy={admin.pending} close={close} confirm={async () => {
        await admin.submit({ action: selection.mode, agent: row.id, revision: row.revision }, company)
        close()
      }}>
      <p>{company.name} · {row.name} · {row.role}</p>
      <p>{row.model} · {account(scope, row)} · {row.environment}</p><p>{decision[1]}</p>
    </Confirm>}
  </Section>
}
