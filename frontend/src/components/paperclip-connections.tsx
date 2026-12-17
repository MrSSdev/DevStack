import { useState } from 'react'
import { ExternalLink, Plus } from 'lucide-react'
import { companyUrl, message, methodName, scopeName, type Account, type Admin, type Company, type Provider, type Scope } from '@/lib/paperclip-admin'
import { PanelMessage, StateBadge } from './ai-panel/panel-state'
import { Actions, Confirm, Editor, Section } from './paperclip-controls'
import { Button } from './ui/button'
import { DialogClose, DialogFooter } from './ui/dialog'
import { Input } from './ui/input'
import { NativeSelect } from './ui/native-select'

type Props = { admin: Admin; company: Company; scope: Scope }
const states: Record<string, string> = {
  connected: 'Połączono', needs_attention: 'Wymaga autoryzacji', expired: 'Autoryzacja wygasła', revoked: 'Cofnięto',
}
function authorization(company: Company, item: Provider, identity: string, reconnect?: Account) {
  const params = new URLSearchParams({ source: item.slug, method: item.key, identity })
  if (reconnect) params.set('reconnect', reconnect.id)
  else params.set('new', '1')
  return companyUrl(company) + 'apps/connect?' + params
}

export function AddConnection({ admin, company, scope, close, draftMethods, subscriptionOnly = false }: Props & {
  close: () => void; draftMethods?: Provider[]; subscriptionOnly?: boolean
}) {
  const providers = (draftMethods ?? scope.providers).filter(p => p.scopes.length && (!subscriptionOnly ||
    (p.provider === 'openai' && p.method === 'subscription')))
  const [slug, choose] = useState(providers.find(p => p.provider === 'openai')?.slug ?? providers[0]?.slug)
  const methods = providers.filter(p => p.slug === slug)
  const [key, setKey] = useState('')
  const item = methods.find(p => p.key === key) ?? methods[0]
  const [preferred, setIdentity] = useState('organization')
  const identity = item?.scopes.includes(preferred) ? preferred : item?.scopes[0]
  const [dirty, setDirty] = useState(false)
  const [previous, setPrevious] = useState<string[]>()
  const [error, setError] = useState('')
  const candidates = previous && scope.connections.filter(c => !previous.includes(c.id) && c.status === 'connected'
    && c.slug === item?.slug && c.method === item?.method && c.scope === (identity === 'organization' ? 'shared' : 'personal'))
  async function save(form: HTMLFormElement) {
    const data = new FormData(form)
    form.reset()
    setDirty(false)
    const result = await admin.submit({ action: 'key-create', slug, name: String(data.get('name')).trim(),
      scope: identity, apiKey: data.get('apiKey'), allAgents: data.has('allAgents') }, company)
    if (['confirmed', 'unconfirmed'].includes(result.state)) close()
    else setError(message(result.state))
  }
  return <Editor title="Dodaj połączenie" context={company.name} close={close} dirty={dirty} busy={admin.pending}>
    {!item ? <PanelMessage>Brak zgodnych metod logowania.</PanelMessage> : <>
      <label className="grid gap-1">Dostawca
        <NativeSelect value={slug} onChange={event => { choose(event.target.value); setKey(''); setPrevious(undefined) }}>
          {providers.filter((p, index) => providers.findIndex(x => x.slug === p.slug) === index)
            .map(p => <option key={p.slug} value={p.slug}>{p.name}</option>)}
        </NativeSelect>
      </label>
      <label className="grid gap-1">Metoda
        <NativeSelect value={item.key} onChange={event => { setKey(event.target.value); setPrevious(undefined) }}>
          {methods.map(p => <option key={p.key} value={p.key}>{methodName(p.method)}</option>)}
        </NativeSelect>
      </label>
      <label className="grid gap-1">Zakres
        <NativeSelect value={identity} onChange={event => { setIdentity(event.target.value); setPrevious(undefined) }}>
          {item.scopes.map(s => <option key={s} value={s}>{s === 'user' ? 'Osobiste' : 'Organizacja'}</option>)}
        </NativeSelect>
      </label>
      {item.direct ? <form key={slug} className="grid min-w-0 gap-3" onChange={() => setDirty(true)}
        onSubmit={event => { event.preventDefault(); void save(event.currentTarget) }}>
        <label className="grid gap-1">Nazwa połączenia<Input name="name" required maxLength={160} /></label>
        <label className="grid gap-1">Klucz API<Input name="apiKey" type="password" autoComplete="new-password" required maxLength={8192} /></label>
        <label className="flex min-h-10 items-center gap-2"><input name="allAgents" type="checkbox" />Udostępnij wszystkim agentom organizacji</label>
        <p className="text-muted-foreground">Paperclip sprawdzi klucz u dostawcy. DevStack Native wymaga subskrypcji Codex.</p>
        {error && <PanelMessage error>{error}</PanelMessage>}
        <DialogFooter><DialogClose render={<Button type="button" variant="outline" />}>Anuluj</DialogClose>
          <Button type="submit" disabled={admin.pending}>Dodaj połączenie</Button></DialogFooter>
      </form> : <>
        <p className="text-muted-foreground">Sprawdź zakres i dostęp agentów w Paperclip. {item.method === 'subscription' &&
          'Jeśli logowanie wymaga środowiska, wybierz Local. Po autoryzacji kliknij Connect. Wykonawca pozostanie bez zmian.'}</p>
        {candidates && <PanelMessage>{candidates.length ? 'Nowe połączenia do sprawdzenia · ' + candidates.map(c => c.name).join(', ') :
          'Oczekiwanie na potwierdzenie z Paperclip.'}</PanelMessage>}
        <DialogFooter>
          <DialogClose render={<Button variant="outline" />}>Zamknij</DialogClose>
          {previous && <Button variant="outline" onClick={admin.refreshScope}>Sprawdź stan</Button>}
          <a className="inline-flex min-h-10 items-center gap-2 rounded-lg bg-primary px-3 font-medium text-primary-foreground hover:bg-button-primary-hover"
            href={authorization(company, item, identity)} onClick={() => setPrevious(scope.connections.map(c => c.id))} target="_blank" rel="noopener noreferrer">
            <ExternalLink className="size-4" />Autoryzuj w Paperclip</a>
        </DialogFooter>
      </>}
    </>}
    {!item && <DialogClose render={<Button variant="outline" />}>Zamknij</DialogClose>}
  </Editor>
}

export function Connections({ admin, company, scope }: Props) {
  const [editor, edit] = useState<Account | 'new'>()
  const [remove, setRemove] = useState<Account>()
  const [dirty, setDirty] = useState(false)
  const usages = (item: Account) => scope.agents.filter(agent => agent.connection === item.id)
  const enabled = !admin.error && !admin.scopeError && company.status === 'active' && admin.overview?.groups.includes('connections') && !scope.issues.includes('connections')
  return <Section title="Połączenia AI" context={company.name} refresh={admin.refreshScope}
    action={<Button size="sm" className="min-h-10" disabled={!enabled || admin.pending} onClick={() => edit('new')}><Plus />Dodaj połączenie</Button>}>
    {!enabled && <PanelMessage error>Nie potwierdzono możliwości zarządzania połączeniami.</PanelMessage>}
    {enabled && !scope.connections.length && <PanelMessage>Brak połączeń AI w tej organizacji.</PanelMessage>}
    <ul className="max-h-80 divide-y overflow-y-auto">{scope.connections.map(item => {
      const provider = scope.providers.find(p => p.slug === item.slug && p.method === item.method)
      const identity = item.scope === 'shared' ? 'organization' : 'user'
      const users = usages(item)
      return <li key={item.revision} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 py-2 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto_auto]">
        <div><p className="font-medium">{item.name}</p>
          <p className="text-xs text-muted-foreground">{provider?.name ?? item.provider}{item.default && ' · Domyślne'}{item.routed && ' · Routing'}</p></div>
        <div className="col-start-1 text-xs text-muted-foreground md:col-auto">{methodName(item.method)} · {scopeName(item)}
          {!!users.length && <p>Przypisani agenci · {users.length}</p>}</div>
        <div className="col-start-1 md:col-auto"><StateBadge ready={item.status === 'connected'}>{states[item.status] ?? 'Niepotwierdzone'}</StateBadge></div>
        <div className="col-start-2 row-start-1 md:col-auto md:row-auto"><Actions label={item.name} items={[
          { name: 'Sprawdź stan', run: admin.refreshScope },
          enabled && item.manage && { name: 'Zmień nazwę', run: () => { setDirty(false); edit(item) } },
          enabled && item.manage && !!provider && !item.routed && { name: item.scope === 'shared' ? 'Autoryzuj ponownie (tylko twórca)' : 'Autoryzuj ponownie', href: authorization(company, provider, identity, item) },
          { name: 'Otwórz katalog', href: companyUrl(company) + 'apps/category/ai' },
          enabled && item.manage && { name: 'Usuń połączenie', run: () => setRemove(item), danger: true },
        ]} /></div>
      </li>
    })}</ul>
    {editor === 'new' && <AddConnection admin={admin} scope={scope} company={company} close={() => edit(undefined)} />}
    {editor && editor !== 'new' && <Editor title="Zmień nazwę połączenia" context={company.name} dirty={dirty} close={() => edit(undefined)} busy={admin.pending}>
      <form className="grid gap-3" onChange={() => setDirty(true)} onSubmit={async event => {
        event.preventDefault()
        await admin.submit({ action: 'connection-edit', connection: editor.revision, name: String(new FormData(event.currentTarget).get('name')).trim() }, company)
        edit(undefined)
      }}>
        <label className="grid gap-1">Nazwa<Input defaultValue={editor.name} name="name" required maxLength={160} /></label>
        <DialogFooter><DialogClose render={<Button type="button" variant="outline" />}>Anuluj</DialogClose><Button disabled={admin.pending}>Zapisz</Button></DialogFooter>
      </form>
    </Editor>}
    {remove && <Confirm title="Usunąć połączenie?" label="Usuń połączenie" danger busy={admin.pending}
      close={() => setRemove(undefined)} confirm={async () => {
        await admin.submit({ action: 'connection-remove', connection: remove.revision }, company)
        setRemove(undefined)
      }}>
      <p>{company.name} · {remove.name}</p>
      <p>Agenci stracą dostęp do tego konta, także przy wyborze domyślnym. Paperclip może cofnąć udostępnienia.</p>
      <p>Bezpośrednie przypisania · {usages(remove).map(a => a.name).join(', ') || 'brak widocznych'}</p>
    </Confirm>}
  </Section>
}
