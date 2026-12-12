import { useId, useRef, useState, type FormEvent } from 'react'
import { Dialog } from '@base-ui/react/dialog'
import { Settings2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { confirmsPaperclipOwnerRecovery } from '@/lib/paperclip-panel'
import { submitPaperclipOwnerRecovery, type PaperclipOwnerRecoveryFields } from '@/lib/api'

const paperclipPanel = 'https://paperclip.local/'
type Outcome = 'idle' | 'pending' | 'confirmed' | 'unconfirmed' | 'passwords-differ' | 'reauth-required'

export function PaperclipSettings({ csrf, recoveryAvailable }: { csrf: string; recoveryAvailable: boolean }) {
  const trigger = useRef<HTMLButtonElement>(null)
  const close = useRef<HTMLButtonElement>(null)
  const form = useRef<HTMLFormElement>(null)
  const emailField = useRef<HTMLInputElement>(null)
  const newPasswordField = useRef<HTMLInputElement>(null)
  const confirmation = useRef<HTMLInputElement>(null)
  const devstackPasswordField = useRef<HTMLInputElement>(null)
  const dialogOpen = useRef(false)
  const inFlight = useRef(false)
  const instructions = useId()
  const [outcome, setOutcome] = useState<Outcome>('idle')

  function openChanged(open: boolean) {
    dialogOpen.current = open
    if (!open) {
      form.current?.reset()
      if (!inFlight.current) setOutcome('idle')
    }
  }

  async function recover(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!recoveryAvailable || !csrf || inFlight.current) return
    const email = emailField.current?.value
    const new_password = newPasswordField.current?.value
    const devstack_password = devstackPasswordField.current?.value
    if (typeof email !== 'string' || typeof new_password !== 'string' || typeof devstack_password !== 'string' ||
        !email.trim() || !new_password || !devstack_password) return
    if (new_password !== confirmation.current?.value) {
      setOutcome('passwords-differ')
      confirmation.current?.focus()
      return
    }
    const payload: PaperclipOwnerRecoveryFields = { email: email.trim(), new_password, devstack_password }
    // The fields have no native names: a native form submission has no
    // credential values. Passwords are never in React state,
    // a notification, browser storage, the URL or surfaced server errors.
    inFlight.current = true
    event.currentTarget.reset()
    setOutcome('pending')
    let result: Outcome = 'unconfirmed'
    try {
      const response = await submitPaperclipOwnerRecovery(csrf, payload)
      if (response.status === 200 && confirmsPaperclipOwnerRecovery(await response.json())) result = 'confirmed'
      // The exact protected route only returns 401 before dispatching a
      // credential change (either stale session or fresh proof rejected).
      if (response.status === 401) result = 'reauth-required'
    } catch {
      // A transport failure may happen after a committed action. Do not retry
      // automatically or render exception/server content.
    } finally {
      inFlight.current = false
      setOutcome(dialogOpen.current ? result : 'idle')
    }
  }

  return <Dialog.Root onOpenChange={openChanged}>
    <Dialog.Trigger ref={trigger} render={<Button type="button" variant="outline" className="min-h-11" />}>
      <Settings2 aria-hidden="true" />Ustawienia
    </Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Backdrop className="fixed inset-0 z-50 bg-black/50" />
      <Dialog.Popup initialFocus={close} finalFocus={trigger}
        className="fixed left-1/2 top-1/2 z-50 max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-y-auto rounded-xl border bg-card p-4 text-card-foreground shadow-xl">
        <div className="space-y-1">
          <Dialog.Title className="font-semibold">Ustawienia Paperclip</Dialog.Title>
          <Dialog.Description className="text-sm text-muted-foreground">
            Konto lokalnego panelu Paperclip i opcje administracyjne. Dostęp do projektów i sesje pozostają w zakładce AI.
          </Dialog.Description>
        </div>
        <section className="space-y-2" aria-label="Lokalne konto Paperclip">
          <h3 className="text-sm font-semibold">Lokalne konto Paperclip</h3>
          <p className="text-sm text-muted-foreground">
            To konto służy wyłącznie do lokalnego panelu Paperclip. Nie jest kontem subskrypcji Codexa.
          </p>
          <a className="inline-flex min-h-11 items-center gap-1 text-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring"
            href={paperclipPanel} target="_blank" rel="noopener noreferrer">
            Otwórz panel Paperclip <span className="sr-only">(nowa karta)</span>
          </a>
        </section>
        <section className="space-y-1 border-t pt-3" aria-label="Organizacja Paperclip">
          <h3 className="text-sm font-semibold">Organizacja Paperclip</h3>
          <p className="text-sm text-muted-foreground">
            Organizacje wybierasz w Paperclip. DevStack nie zmienia tu organizacji; powiązania projektów są osobną operacją.
          </p>
        </section>
        <section className="space-y-2 border-t pt-3" aria-label="Opcje administratora">
          <h3 className="text-sm font-semibold">Opcje administratora</h3>
          {recoveryAvailable ? <form ref={form} method="post" onSubmit={recover} autoComplete="off" className="space-y-3"
            aria-describedby={instructions} aria-busy={outcome === 'pending'}>
            <p id={instructions} className="text-sm text-muted-foreground">
              Ustaw nowe dane logowania istniejącego właściciela Paperclip. Zmianę potwierdzasz aktualnym hasłem administratora DevStack.
              Nie wpisuj starego hasła Paperclip. Bieżące sesje przeglądarkowe tego konta zostaną wylogowane.
              Połączenie Codexa i klucze CLI nie zmienią się.
            </p>
            <fieldset disabled={outcome === 'pending'} className="space-y-3">
              <label className="block space-y-1 text-sm">
                <span>Alias logowania Paperclip (adres e-mail)</span>
                <Input ref={emailField} type="email" required maxLength={254} autoComplete="off" spellCheck={false} />
              </label>
              <label className="block space-y-1 text-sm">
                <span>Nowe hasło Paperclip</span>
                <Input ref={newPasswordField} type="password" required minLength={8} maxLength={128} autoComplete="new-password" />
              </label>
              <label className="block space-y-1 text-sm">
                <span>Powtórz nowe hasło Paperclip</span>
                <Input ref={confirmation} type="password" required minLength={8} maxLength={128} autoComplete="new-password" />
              </label>
              <label className="block space-y-1 text-sm">
                <span>Aktualne hasło administratora DevStack</span>
                <Input ref={devstackPasswordField} type="password" required maxLength={300} autoComplete="current-password" />
              </label>
              <Button type="submit" className="min-h-11 max-w-full whitespace-normal">
                Ustaw nowe dane logowania
              </Button>
            </fieldset>
          </form> : <p className="text-sm text-muted-foreground">
            Odzyskiwanie konta Paperclip jest niedostępne w tej instalacji.
          </p>}
          {outcome === 'pending' && <p role="status" className="text-sm">Trwa potwierdzanie zmiany.</p>}
          {outcome === 'confirmed' && <p role="status" className="text-sm">
            Potwierdzono zmianę danych logowania Paperclip. Zaloguj się ponownie w Paperclip, używając nowych danych.
          </p>}
          {outcome === 'passwords-differ' && <p role="alert" className="text-sm text-destructive">
            Nowe hasła Paperclip nie są identyczne.
          </p>}
          {outcome === 'reauth-required' && <p role="alert" className="text-sm text-destructive">
            Nie potwierdzono ponownej autoryzacji DevStack. Sprawdź aktualne hasło administratora lub zaloguj się ponownie w DevStack.
          </p>}
          {outcome === 'unconfirmed' && <p role="alert" className="text-sm text-destructive">
            Nie udało się potwierdzić wyniku. Nie ponawiaj resetu, dopóki nie sprawdzisz logowania w Paperclip.
          </p>}
        </section>
        <div className="flex justify-end">
          <Dialog.Close render={<Button ref={close} type="button" variant="outline" className="min-h-11" />}>
            Zamknij
          </Dialog.Close>
        </div>
      </Dialog.Popup>
    </Dialog.Portal>
  </Dialog.Root>
}
