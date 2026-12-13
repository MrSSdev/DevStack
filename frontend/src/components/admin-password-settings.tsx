import { useRef, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { submitAdminPasswordChange } from '@/lib/api'

export function AdminPasswordSettings({ csrf, onChanged }: { csrf: string; onChanged: () => void }) {
  const form = useRef<HTMLFormElement>(null)
  const current = useRef<HTMLInputElement>(null)
  const next = useRef<HTMLInputElement>(null)
  const confirmation = useRef<HTMLInputElement>(null)
  const inFlight = useRef(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  async function change(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!csrf || inFlight.current) return
    const oldPassword = current.current?.value ?? ''
    const newPassword = next.current?.value ?? ''
    const repeated = confirmation.current?.value ?? ''
    if (newPassword !== repeated) {
      setError('Nowe hasła DevStack nie są identyczne.')
      confirmation.current?.focus()
      return
    }
    const bytes = new TextEncoder().encode(newPassword).length
    if (!oldPassword || bytes < 14 || bytes > 200 || oldPassword === newPassword) {
      setError('Nowe hasło musi być inne od aktualnego i mieć 14–200 bajtów.')
      return
    }
    inFlight.current = true
    setPending(true)
    setError('')
    form.current?.reset()
    let message = 'Nie potwierdzono zmiany hasła. Przed ponowieniem sprawdź logowanie.'
    try {
      const response = await submitAdminPasswordChange(csrf, oldPassword, newPassword, repeated)
      if (response.status === 200) {
        const reply = await response.json()
        if (reply?.ok === true && Object.keys(reply).length === 2 &&
            reply.result?.state === 'confirmed' && Object.keys(reply.result).length === 1) {
          onChanged()
          return
        }
      } else if (response.status === 401) {
        message = 'Nie potwierdzono aktualnego hasła lub sesji DevStack.'
      } else if (response.status === 409) {
        message = 'Trwa inna zmiana hasła lub sesja straciła ważność. Sprawdź logowanie.'
      } else if (response.status === 429) {
        message = 'Zbyt wiele prób. Spróbuj za 15 minut.'
      }
    } catch {
      // An interrupted response may follow a committed change.
    } finally {
      setPending(false)
      inFlight.current = false
    }
    setError(message)
  }

  return <Card>
    <CardHeader><CardTitle>Hasło administratora DevStack</CardTitle></CardHeader>
    <CardContent>
      <form ref={form} onSubmit={change} method="post" className="space-y-3" aria-label="Zmiana hasła DevStack" aria-busy={pending}>
        <p className="text-sm text-muted-foreground">Po zmianie wszystkie dotychczasowe sesje DevStack wymagają ponownego logowania.</p>
        <fieldset disabled={pending} className="space-y-3">
          <label className="block space-y-1 text-sm"><span>Aktualne hasło DevStack</span>
            <Input ref={current} type="password" autoComplete="current-password" required maxLength={300}/>
          </label>
          <label className="block space-y-1 text-sm"><span>Nowe hasło DevStack</span>
            <Input ref={next} type="password" autoComplete="new-password" required maxLength={200}/>
          </label>
          <label className="block space-y-1 text-sm"><span>Powtórz nowe hasło DevStack</span>
            <Input ref={confirmation} type="password" autoComplete="new-password" required maxLength={200}/>
          </label>
          <Button type="submit" disabled={!csrf} className="min-h-11 max-w-full whitespace-normal">
            {pending ? 'Potwierdzanie zmiany…' : 'Zmień hasło DevStack'}
          </Button>
        </fieldset>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </form>
    </CardContent>
  </Card>
}
