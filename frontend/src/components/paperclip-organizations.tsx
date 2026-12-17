import { useState, type ReactNode } from 'react'
import { Building2, ExternalLink, Plus } from 'lucide-react'
import { runOperation } from '@/lib/api'
import { companyUrl, message, type Admin, type Company } from '@/lib/paperclip-admin'
import { nativeOrganizationAction, paperclipPanelUrl, type NativeOrganization } from '@/lib/paperclip-panel'
import { Button } from './ui/button'
import { DialogClose, DialogFooter } from './ui/dialog'
import { Input } from './ui/input'
import { Textarea } from './ui/textarea'
import { NativeSelect } from './ui/native-select'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'
import { Actions, Confirm, Editor, Section } from './paperclip-controls'

export function BoardLogin({ admin }: { admin: Admin }) {
  const [approval, setApproval] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  async function send(action: 'connect' | 'confirm') {
    setBusy(true)
    setError(false)
    try {
      const result = await runOperation<{ state: string; path?: string }>('/api/paperclip/admin/projects',
        admin.csrf, { action }, { title: 'Łączenie z Paperclip' })
      if (result?.state === 'approval' && result.path?.startsWith('/cli-auth/')) setApproval(result.path)
      else if (result?.state === 'confirmed') { setApproval(''); admin.refresh() }
      else setError(true)
    } finally { setBusy(false) }
  }
  return <div className="flex flex-wrap items-center gap-2">
    {approval && <>
      <a target="_blank" rel="noreferrer" className="inline-flex min-h-11 items-center gap-2 underline"
        href={paperclipPanelUrl + approval.slice(1)}>Zatwierdź w Paperclip <ExternalLink className="size-4" /></a>
      <Button variant="outline" disabled={busy} onClick={() => void send('confirm')}>Sprawdź połączenie</Button>
    </>}
    <Button variant="outline" disabled={busy} onClick={() => void send('connect')}>
      {approval || admin.overview?.authorization === 'authorized' ? 'Połącz ponownie' : 'Połącz Paperclip'}
    </Button>
    {error && <PanelMessage error>Nie potwierdzono autoryzacji.</PanelMessage>}
  </div>
}

export function IntegrationStatus({ admin, children }: { admin: Admin; children: ReactNode }) {
  const { error } = admin
  const overview = error ? undefined : admin.overview
  const allowed = overview?.authorization === 'authorized'
  return <Section title="Status integracji" refresh={admin.refresh} action={
    <a className="inline-flex min-h-10 items-center gap-2 rounded-md border bg-card px-3 text-sm font-medium hover:bg-secondary"
      href={paperclipPanelUrl} target="_blank" rel="noopener noreferrer"><ExternalLink className="size-4" />Otwórz Paperclip</a>}>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
      <div><p className="mb-1 text-xs text-muted-foreground">Paperclip</p>
        <StateBadge ready={!!overview}>{overview ? 'Połączono' : error ? 'Niedostępny' : 'Sprawdzanie…'}</StateBadge>
        {overview?.version && <span className="ml-1 inline-block text-xs text-muted-foreground">{overview.version.slice(0, 7)}</span>}
      </div>
      <div><p className="mb-1 text-xs text-muted-foreground">Autoryzacja</p>
        <StateBadge ready={allowed}>{allowed ? 'Właściciel' : overview ? 'Wymaga połączenia' : 'Niepotwierdzona'}</StateBadge>
      </div>
      <div><p className="mb-1 text-xs text-muted-foreground">API</p>
        <StateBadge ready={overview?.groups.length === 3}>{overview?.groups.length === 3 ? 'Zgodne' : 'Niepotwierdzone'}</StateBadge>
      </div>
      {children}
    </div>
    {error && <PanelMessage error>{message(error)}</PanelMessage>}
    {overview && overview.groups.length !== 3 && <PanelMessage error>{message('incompatible')}</PanelMessage>}
    {overview && !allowed && <><PanelMessage>{message(overview.authorization)}</PanelMessage><BoardLogin admin={admin} /></>}
  </Section>
}

export function IntegrationSettings({ admin }: { admin: Admin }) {
  return <Section title="Ustawienia integracji">
    <p>Autoryzacja administracyjna · {admin.overview?.authorization === 'authorized' && !admin.error ? 'Właściciel' : 'Niepotwierdzona'}</p>
    <BoardLogin admin={admin} />
    <a className="inline-flex min-h-10 items-center underline" href="#/settings/access">Konto Paperclip i odzyskiwanie dostępu</a>
    <details>
      <summary className="cursor-pointer py-2 font-medium">Diagnostyka Native i zgodność API</summary>
      <div className="space-y-2 py-2">
        <p>Wersja Paperclip · {admin.overview?.version ?? 'niepotwierdzona'}</p>
        <p>Zweryfikowane kontrakty OpenAPI · {admin.overview?.groups.join(', ') || 'brak'}</p>
        <p>Panel · <a className="underline" target="_blank" rel="noreferrer" href={paperclipPanelUrl}>paperclip.local</a></p>
        {admin.company && <a className="inline-flex min-h-10 items-center underline" target="_blank" rel="noreferrer"
          href={companyUrl(admin.company) + 'company/settings'}>Ustawienia organizacji w Paperclip</a>}
        <p className="text-muted-foreground">Licznik obejmuje aktywne sesje, także Qwen Process. Pojemność dotyczy wspólnych kanałów Native.
          Kreska oznacza brak aktualnego potwierdzenia. Logowanie Local nie zmienia wykonawcy.</p>
        <p>DevStack Native · {admin.scope?.native ? 'potwierdzono zgodność z Codex Runner' : 'brak potwierdzenia zgodności'}</p>
        <p>Adaptery dostępne w Paperclip · {admin.scope?.adapters.join(', ') || 'brak danych'}</p>

      </div>
    </details>
  </Section>
}

type Decision = { action: 'archive'; company: Company } |
  { action: 'attach' | 'detach'; company: NativeOrganization; revision: string }
const source = { none: 'Niepodłączona', manual: 'Podłączona ręcznie', project: 'Przez projekt', default: 'Domyślna' }

export function OrganizationSelector({ admin }: { admin: Admin }) {
  const { company, overview, pending } = admin
  const companies = overview?.companies ?? []
  if (!companies.length) return null
  return <label className="grid min-w-0 items-center gap-2 text-sm sm:grid-cols-[auto_minmax(0,1fr)]">
      Aktywna organizacja
      <NativeSelect value={company?.id ?? ''} disabled={pending} onChange={event => {
        admin.select(event.target.value); admin.setNotice('')
      }}>
        {companies.map(c => <option key={c.id} value={c.id}>{c.name} · {c.prefix}</option>)}
      </NativeSelect>
    </label>
}

export function PaperclipOrganizations({ admin, showAgents }: { admin: Admin; showAgents: () => void }) {
  const { overview, directory, pending } = admin
  const [decision, decide] = useState<Decision>()
  const [edit, setEdit] = useState<Company | 'new'>()
  const [dirty, setDirty] = useState(false)
  const [offer, setOffer] = useState('')
  const companies = overview?.companies ?? []
  const native = directory?.state === 'ready' ? directory : undefined
  const rows = [...companies, ...(native?.companies.filter(n => !companies.some(c => c.id === n.id)) ?? [])]
  const canCreate = !admin.error && overview?.authorization === 'authorized' && overview.groups.includes('companies')
  function open(row: Company | 'new') { setDirty(false); setEdit(row) }
  async function save(form: FormData) {
    if (!edit) return
    const reply = await admin.submit({ action: edit === 'new' ? 'company-create' : 'company-edit',
      name: String(form.get('name')).trim(), description: form.get('description') }, edit === 'new' ? undefined : edit)
    if (reply.company) setOffer(reply.company)
    if (reply.state === 'confirmed' || reply.state === 'unconfirmed') setEdit(undefined)
  }
  async function confirm(item: Decision) {
    if (item.action === 'archive') await admin.submit({ action: 'archive' }, item.company)
    else await admin.enroll(item.company, item.revision, item.action)
    decide(undefined)
    setOffer('')
  }
  return <Section title="Organizacje" refresh={admin.refresh} action={
    <Button size="sm" className="min-h-10" disabled={!canCreate || pending} onClick={() => open('new')}><Plus />Dodaj organizację</Button>}>
    {directory && directory.state !== 'ready' && <PanelMessage>Native · {message(directory.state)}</PanelMessage>}
    {native?.localOnly && <PanelMessage>Nie potwierdzono katalogu Paperclip. Możesz odłączyć lokalne połączenie po sprawdzeniu jego oznaczenia.</PanelMessage>}
    {!rows.length && <PanelMessage>{canCreate ? 'Brak organizacji. Dodaj pierwszą organizację.' :
      overview || admin.error ? 'Katalog jest niedostępny.' : 'Pobieranie organizacji…'}</PanelMessage>}
    <ul className="max-h-80 divide-y overflow-y-auto">
      {rows.map(row => {
        const c = 'owned' in row ? row : undefined
        const local = native?.companies.find(n => n.id === row.id)
        const change = local && nativeOrganizationAction(local)
        const enroll = () => { if (native && change && local) decide({ action: change, company: local, revision: native.revision }) }
        const editable = !admin.error && c?.owned && c.status === 'active'
        return <li key={row.id} className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 py-2 sm:grid-cols-[auto_minmax(0,1fr)_auto_auto]">
          <Building2 className="size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <p className="line-clamp-2 font-medium" title={row.name}>{row.name} · {row.prefix}</p>
            <p className="text-xs text-muted-foreground">{c?.status === 'active' ? 'Aktywna' : c?.status ?? 'Niepotwierdzona'}
              {c && <> · Agenci {c.agents} · Projekty {c.projects}</>}</p>
          </div>
          <div className="col-start-2 sm:col-auto"><StateBadge ready={!!local && local.source !== 'none'}>Native · {local ? source[local.source] : '—'}</StateBadge></div>
          <div className="col-start-3 row-span-2 row-start-1 sm:col-auto sm:row-auto"><Actions label={row.name + ' · ' + row.prefix} items={[
            !!c && { name: 'Wybierz organizację', run: () => { admin.select(row.id); admin.setNotice('') } },
            editable && { name: c.agents ? 'Pokaż agentów' : 'Dodaj pierwszego agenta', run: () => {
              admin.select(c.id); admin.setNotice(''); showAgents()
            } },
            editable && { name: 'Edytuj', run: () => open(c) },
            change && (change === 'detach' || !!editable) && { name: change === 'attach' ? 'Podłącz do Native' : 'Odłącz od Native', run: enroll },
            !!c && { name: 'Otwórz w Paperclip', href: companyUrl(c) + 'dashboard' },
            editable && local?.source === 'none' && { name: 'Archiwizuj', danger: true, run: () => decide({ action: 'archive', company: c }) },
          ]} /></div>
          {offer === row.id && change === 'attach' && <Button className="col-span-full w-fit" variant="outline" onClick={enroll}>Podłącz do Native</Button>}
        </li>
      })}
    </ul>
    {edit && <Editor title={edit === 'new' ? 'Dodaj organizację' : 'Edytuj organizację'} busy={pending} dirty={dirty}
      context="Paperclip zapisze dane organizacji. Dostęp do projektów pozostaje bez zmian." close={() => setEdit(undefined)}>
      <form className="grid min-w-0 gap-3" onChange={() => setDirty(true)}
        onSubmit={event => { event.preventDefault(); void save(new FormData(event.currentTarget)) }}>
        <label className="grid gap-1">Nazwa<Input name="name" required maxLength={160} defaultValue={edit === 'new' ? '' : edit.name} /></label>
        <label className="grid gap-1">Opis<Textarea name="description" maxLength={3000} defaultValue={edit === 'new' ? '' : edit.description ?? ''} /></label>
        {admin.notice && !['confirmed', 'ready'].includes(admin.notice) && <PanelMessage error>{message(admin.notice)}</PanelMessage>}
        <DialogFooter><DialogClose render={<Button type="button" variant="outline" />}>Anuluj</DialogClose>
          <Button type="submit" disabled={pending}>{edit === 'new' ? 'Utwórz organizację' : 'Zapisz'}</Button></DialogFooter>
      </form>
    </Editor>}
    {decision && <Confirm title={decision.action === 'archive' ? 'Archiwizować organizację?' :
      decision.action === 'attach' ? 'Podłączyć organizację do DevStack Native?' : 'Odłączyć organizację od DevStack Native?'}
      label={decision.action === 'archive' ? 'Archiwizuj' : decision.action === 'attach' ? 'Potwierdź podłączenie' : 'Potwierdź odłączenie'}
      close={() => decide(undefined)} busy={pending} danger={decision.action !== 'attach'} confirm={() => void confirm(decision)}>
      <strong>{decision.company.name} · {decision.company.prefix}</strong>
      <p>{decision.action === 'archive' ? 'Paperclip wstrzyma agentów i może anulować bieżące wykonania.' :
        decision.action === 'attach' ? 'Umożliwi Chat i kwalifikację w Native bez dostępu do plików, usług ani przydziałów projektowych.' :
          'Organizacja utraci dostęp do Native. Agenci i dane pozostaną w Paperclip.'}</p>
    </Confirm>}
  </Section>
}
