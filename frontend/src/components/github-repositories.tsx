import { useId, useRef, useState } from 'react'
import { Eye, GitFork, Pencil, Plus } from 'lucide-react'
import { Combobox, ComboboxContent, ComboboxEmpty, ComboboxInput, ComboboxItem, ComboboxList } from '@/components/ui/combobox'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Button } from '@/components/ui/button'
import { repositorySelection, type Access, type RepositoryChange, type RepositoryRow } from '@/lib/github'

export const accessLabels = {
  none: 'Brak dostępu', read: 'Odczyt', ask: 'Odczyt i zapis za zgodą', write: 'Odczyt i zapis bez potwierdzania',
}
const restrictedMessage = 'Aby zmienić przypisania, najpierw cofnij dostęp do repozytoriów spoza aktualnej listy GitHub. Jeżeli jest ich kilka, cofnij wszystkie przypisania i dodaj je ponownie.'

type Editor = { revision: string; row?: RepositoryRow; editable: boolean }
type Props = {
  rows: RepositoryRow[]; revision: string; editable: boolean; ready: boolean; disabled: boolean
  creation?: boolean; failed?: boolean; save: (change: RepositoryChange) => boolean | Promise<boolean>
}

export function GitHubRepositories({ rows, revision, editable, ready, disabled, creation, failed, save }: Props) {
  const { assigned, remaining, restricted, canRemove } = repositorySelection(rows)
  const [editor, setEditor] = useState<Editor>()
  const [selection, setSelection] = useState<RepositoryRow | null>(null)
  const [query, setQuery] = useState('')
  const [access, setAccess] = useState<Access>('read')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState(false)
  const inputId = useId()
  const input = useRef<HTMLInputElement>(null)
  const level = useRef<HTMLSelectElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const existing = editor?.row
  const target = existing ?? selection
  const stale = failed || revision !== editor?.revision || (target && !(existing ? assigned : remaining).some(
    row => row.id === target.id && row.name === target.name && row.access === target.access && row.available === target.available))
  const locked = disabled || submitting || !!stale
  const canEdit = editor?.editable && editable && !restricted
  const canSave = canEdit && target && target.access !== access && (!!existing || query === target.name)

  function show(button: HTMLButtonElement, row?: RepositoryRow) {
    trigger.current = button
    setEditor({ revision, row, editable })
    setSelection(null)
    setQuery('')
    setAccess(row && row.access !== 'none' ? row.access : 'read')
    setError(false)
  }

  async function submit(remove: boolean) {
    if (!editor || locked || !target || !(remove ? existing && canRemove(existing, editable) : canSave)) return
    setSubmitting(true)
    try {
      if (await save({ revision: editor.revision, row: target, access: remove ? 'none' : access })) setEditor(undefined)
      else setError(true)
    } finally { setSubmitting(false) }
  }

  if (!rows.length && !editor) return null
  return <div ref={list} tabIndex={-1} className="grid min-w-0 gap-2">
    {failed && assigned.length > 0 && <p className="text-muted-foreground">Przed zmianą lub cofnięciem dostępu odśwież stan GitHub.</p>}
    {editable && restricted && <p className="text-orange-700 dark:text-orange-300">{restrictedMessage}</p>}
    {!assigned.length && editable && rows.length > 0 && <p className="text-muted-foreground">Nie dodano jeszcze żadnego repozytorium.</p>}
    {assigned.length > 0 && <ul className="min-w-0 divide-y rounded-lg border">
      {assigned.map(row => {
        const label = accessLabels[row.access]
        return <li key={row.id}>
          <button type="button" aria-haspopup="dialog" disabled={disabled || failed || !canRemove(row, editable)} onClick={event => show(event.currentTarget, row)}
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-3 py-2 text-left outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50">
            <GitFork className="size-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1 wrap-anywhere">{row.name}
              {!row.available && ready && <span className="block text-xs text-orange-700 dark:text-orange-300">Poza aktualną listą repozytoriów GitHub.</span>}
            </span>
            <span className="flex shrink-0 items-center gap-1.5" title={label}>
              <span className="sr-only">{label}</span>
              <Eye className="size-4" />
              {row.access !== 'read' && <Pencil className="size-4" />}
              {row.access === 'ask' && <span aria-hidden="true" className="text-xs text-muted-foreground">za zgodą</span>}
            </span>
          </button>
        </li>
      })}
    </ul>}
    {editable && remaining.length > 0 && <Button type="button" className="min-h-11 justify-self-start" variant="outline"
      aria-haspopup="dialog" disabled={disabled} onClick={event => show(event.currentTarget)}>
      <Plus />Dodaj repozytorium
    </Button>}
    <Dialog open={!!editor} onOpenChange={open => { if (!open && !submitting) setEditor(undefined) }}>
      <DialogContent initialFocus={!existing ? input : canEdit ? level : cancel}
        finalFocus={() => trigger.current?.isConnected && !trigger.current.disabled ? trigger.current : list.current}>
        <DialogHeader>
          <DialogTitle>{existing ? 'Dostęp do repozytorium' : 'Dodaj repozytorium'}</DialogTitle>
          <DialogDescription>{existing ? existing.name :
            'Wybierz repozytorium udostępnione aplikacji GitHub i określ dostęp projektu.'}</DialogDescription>
        </DialogHeader>
        {!existing && <Combobox items={remaining} value={selection} inputValue={query} disabled={locked || !canEdit}
          itemToStringLabel={item => item.name} itemToStringValue={item => String(item.id)}
          isItemEqualToValue={(a, b) => a.id === b.id && a.name === b.name}
          onInputValueChange={(text, details) => {
            setQuery(text)
            if (details.reason === 'input-change' && selection && text !== selection.name) {
              setSelection(null)
              setAccess('read')
            }
          }}
          onValueChange={item => {
            if (item?.id !== selection?.id) setAccess('read')
            setSelection(item)
            setQuery(item?.name ?? '')
          }}>
          <div className="grid min-w-0 gap-1">
            <label htmlFor={inputId}>Repozytorium</label>
            <ComboboxInput id={inputId} ref={input} placeholder="Szukaj repozytorium…" triggerLabel="Pokaż repozytoria" />
          </div>
          <ComboboxContent>
            <ComboboxEmpty>Brak pasujących repozytoriów.</ComboboxEmpty>
            <ComboboxList>
              {(row: RepositoryRow) => <ComboboxItem key={row.id} value={row}>{row.name}</ComboboxItem>}
            </ComboboxList>
          </ComboboxContent>
        </Combobox>}
        {stale ? <p role="alert">Nie potwierdzono aktualności ustawień. Zamknij okno i sprawdź listę ponownie.</p> :
          canEdit ? <>
            <label className="grid min-w-0 gap-1">Dostęp
              <NativeSelect ref={level} disabled={locked || !target} value={access === 'ask' ? 'write' : access}
                onChange={event => setAccess(event.target.value === 'write' ? 'ask' : 'read')}>
                <NativeSelectOption value="read">Odczyt</NativeSelectOption>
                <NativeSelectOption value="write">Odczyt i zapis</NativeSelectOption>
              </NativeSelect>
            </label>
            {access !== 'read' && <label className="grid min-w-0 gap-1">Zgoda na zapis
              <NativeSelect disabled={locked} value={access}
                onChange={event => setAccess(event.target.value === 'write' ? 'write' : 'ask')}>
                <NativeSelectOption value="ask">Pytaj o zgodę</NativeSelectOption>
                <NativeSelectOption value="write">Zezwalaj bez potwierdzania</NativeSelectOption>
              </NativeSelect>
            </label>}
          </> : <p className="text-muted-foreground">{existing ? <>{accessLabels[existing.access]}. Możesz tylko cofnąć zapisany dostęp.</> :
            'Dodawanie repozytoriów jest niedostępne.'}</p>}
        {!stale && editable && restricted && <p className="text-orange-700 dark:text-orange-300">{restrictedMessage}</p>}
        {creation ? <p className="text-xs text-muted-foreground">Dostęp zostanie nadany przy tworzeniu projektu.</p> :
          <p className="text-sm text-muted-foreground">Zmiana dostępu może unieważnić wcześniejsze zgody na zapis. Nie można cofnąć operacji już wysłanych do GitHub.</p>}
        {error && !stale && <p role="alert">Nie potwierdzono zapisu. Sprawdź bieżący stan projektu.</p>}
        <DialogFooter>
          {existing && !stale && canRemove(existing, editable) && <Button type="button" variant="destructive" className="mr-auto min-h-11" disabled={locked} onClick={() => submit(true)}>
            {creation ? 'Usuń z listy' : 'Cofnij dostęp'}
          </Button>}
          <DialogClose render={<Button type="button" ref={cancel} variant="outline" className="min-h-11" disabled={submitting} />}>
            Anuluj
          </DialogClose>
          {canEdit && <Button type="button" className="min-h-11" disabled={locked || !canSave} onClick={() => submit(false)}>Zapisz</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
}
