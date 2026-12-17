import { useCallback, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { submitDatabaseOwner } from '@/lib/api'

type Props = {
  csrf: string
  admin: boolean
  slug: string
  revision?: string
  schema: string
  disabled: boolean
}

const unknown = 'Nie potwierdzono zmiany. Zamknij połączenia SQL, sprawdź usługę i ponów wybraną operację. Kolejne włączenie ustawi nowe hasło.'
const errors: Record<number, string> = {
  401: 'Zaloguj się ponownie do DevStack.',
  403: 'Sprawdź hasło administratora DevStack i ważność sesji.',
  409: 'Projekt się zmienił lub trwa inna operacja. Odśwież panel.',
  429: 'Zbyt wiele prób. Spróbuj za 15 minut.',
}

export function DatabaseOwnerAccess({ csrf, admin, slug, revision, schema, disabled }: Props) {
  const password = useRef<HTMLInputElement>(null)
  const secret = useRef<HTMLElement>(null)
  const generation = useRef(0)
  const timeout = useRef<number | undefined>(undefined)
  const [user, setUser] = useState('')
  const [message, setMessage] = useState('')
  const [pending, setPending] = useState(false)

  // Neither password belongs in React state, notices or browser storage.
  const clear = useCallback(() => {
    generation.current++
    window.clearTimeout(timeout.current)
    if (password.current) password.current.value = ''
    if (secret.current) secret.current.textContent = ''
    setUser('')
    setMessage('')
  }, [])
  useEffect(() => {
    const hide = () => { if (document.hidden) clear() }
    window.addEventListener('pagehide', clear)
    document.addEventListener('visibilitychange', hide)
    return () => {
      window.removeEventListener('pagehide', clear)
      document.removeEventListener('visibilitychange', hide)
      clear()
    }
  }, [clear, csrf, admin])

  async function change(action: 'enable' | 'disable') {
    if (pending || disabled || !admin || !csrf || !revision || document.hidden) return
    const input = password.current
    if (!input?.reportValidity()) return
    const response = submitDatabaseOwner(csrf, slug, revision, action, input.value)
    clear()
    const request = generation.current
    setPending(true)
    try {
      const reply = await response
      const body = reply.ok ? await reply.json() : null
      if (request !== generation.current || document.hidden) return
      const result = body?.ok === true && body.result
      if (action === 'enable' && result?.state === 'enabled' && secret.current &&
          result.user === 'own' + schema.slice(3) && typeof result.password === 'string' &&
          /^[a-zA-Z0-9_-]{48}$/.test(result.password)) {
        secret.current.textContent = result.password
        setUser(result.user)
        timeout.current = window.setTimeout(clear, 60000)
      } else if (action === 'disable' && result?.state === 'disabled') {
        setMessage('Dostęp właściciela do tej bazy wyłączony.')
      } else {
        setMessage(errors[reply.status] ?? unknown)
      }
    } catch {
      if (request === generation.current) setMessage(unknown)
    } finally {
      setPending(false)
    }
  }

  return <details className="space-y-3 rounded-xl border p-3 text-sm wrap-anywhere"
    onToggle={event => { if (!event.currentTarget.open) clear() }}>
    <summary className="cursor-pointer font-medium">Dostęp właściciela z Windows i WSL</summary>
    <p>Osobne konto dla bazy <code>{schema}</code> na <code>127.0.0.1:3306</code>. Zmiana nie wpływa na konto aplikacji ani agentów.</p>
    {!admin ? <p>Wymagane jest logowanie hasłem administratora DevStack.</p> : !revision ?
      <p>Nie potwierdzono bieżącej wersji projektu. Odśwież panel.</p> : <>
      <p className="text-muted-foreground">Zamknij połączenia tego konta w klientach SQL. Każde włączenie unieważnia poprzednie hasło.</p>
      <fieldset disabled={disabled || pending} className="space-y-2" hidden={!!user}>
        <label className="block space-y-1">
          <span>Hasło administratora DevStack</span>
          <Input ref={password} required maxLength={300} type="password" autoComplete="off" />
        </label>
        <div className="flex flex-wrap gap-2">
          <Button type="button" className="min-h-11" onClick={() => void change('enable')}>Włącz i ustaw nowe hasło</Button>
          <Button type="button" className="min-h-11" variant="outline" onClick={() => void change('disable')}>Wyłącz dostęp</Button>
        </div>
      </fieldset>
      <p role="status">{pending ? 'Potwierdzanie zmiany…' : user ? 'Dostęp włączony. Hasło jest widoczne raz, przez 60 sekund.' : message}</p>
      <div hidden={!user} className="space-y-2">
        <p>Użytkownik <code className="select-all">{user}</code></p>
        <p>Hasło właściciela <code ref={secret} className="block select-all rounded bg-secondary p-2" /></p>
        <p className="text-muted-foreground">Nie zapisuj tego hasła w projekcie. Ukrycie karty przeglądarki usuwa hasło z widoku.</p>
        <Button type="button" variant="secondary" onClick={clear}>Ukryj dane</Button>
      </div>
    </>}
  </details>
}
