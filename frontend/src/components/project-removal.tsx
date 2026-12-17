import { useState } from 'react'
import { Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'

export type RemovalTarget = {
  slug: string
  name: string
  path: string
  database: boolean
  db_name: string
  engine?: string
  deletion_revision?: string
  deletion_pending?: boolean
  deletion_files?: boolean
}

export type RemovalRequest = {
  slug: string
  deletion_revision: string
  confirmation: string
  delete_database: boolean
  delete_files?: true
  confirm_files?: string
}

type Props = {
  project: RemovalTarget
  allowFiles: boolean
  busy: boolean
  onRemove: (data: RemovalRequest) => Promise<void>
}

export function ProjectRemoval(props: Props) {
  const { project: p } = props
  // Never reuse a previous confirmation if this slug was re-registered or
  // the server reports a different deletion stage after a partial failure.
  return <RemovalCard key={JSON.stringify([p.slug, p.deletion_revision, p.deletion_pending, p.deletion_files, props.allowFiles])}
    {...props} />
}

function RemovalCard({ project: p, allowFiles, busy, onRemove }: Props) {
  const [open, setOpen] = useState(false)
  const [confirmation, setConfirmation] = useState('')
  const [database, setDatabase] = useState(false)
  const [files, setFiles] = useState(false)
  const [confirmFiles, setConfirmFiles] = useState('')
  const purge = p.deletion_pending ? p.deletion_files === true : files
  const ready = /^[a-f0-9]{64}$/.test(p.deletion_revision ?? '') &&
    (!p.deletion_pending || typeof p.deletion_files === 'boolean')
  const valid = ready && confirmation === p.slug && (!p.database || database)
    && (!purge || (allowFiles && confirmFiles === p.slug))

  function close() {
    setOpen(false)
    setConfirmation('')
    setDatabase(false)
    setFiles(false)
    setConfirmFiles('')
  }

  return <Card className="border-destructive/35">
    <CardHeader>
      <CardTitle className="text-destructive">Usuwanie projektu</CardTitle>
      <CardDescription>
        {p.deletion_pending
          ? 'Usuwanie przerwano. Część zasobów może już nie istnieć. Dokończ operację w zatwierdzonym zakresie.'
          : 'DevStack usunie lokalny hosting i certyfikat projektu. Domyślnie katalog projektu pozostanie na dysku.'}
      </CardDescription>
    </CardHeader>
    <CardContent className="space-y-3 text-sm wrap-anywhere">
      {!ready ? <p role="alert">Nie potwierdzono aktualnej rejestracji projektu. Odśwież dane.</p>
        : !open ? <Button variant="destructive" disabled={busy} onClick={() => setOpen(true)}>
          <Trash2 />{p.deletion_pending ? 'Dokończ usuwanie' : 'Usuń projekt z DevStack'}
        </Button> : <form className="space-y-3" onSubmit={event => {
          event.preventDefault()
          if (!busy && valid && p.deletion_revision) void onRemove({
            slug: p.slug, deletion_revision: p.deletion_revision, confirmation, delete_database: p.database,
            ...(purge ? { delete_files: true, confirm_files: confirmFiles } : {}),
          })
        }}>
          <p>Potwierdź usunięcie projektu <strong>{p.name}</strong> (<code>{p.slug}</code>).</p>
          {p.database && <label className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/5 p-3">
            <input type="checkbox" className="mt-1 size-4 shrink-0 accent-red-600" disabled={busy} checked={database}
              onChange={event => setDatabase(event.target.checked)} />
            <strong>Potwierdzam trwałe usunięcie bazy MariaDB {p.db_name} i jej kont SQL.</strong>
          </label>}
          <label className="flex items-start gap-3 rounded-lg border p-3">
            <input type="checkbox" className="mt-1 size-4 shrink-0 accent-red-600" checked={purge}
              disabled={busy || p.deletion_pending || !allowFiles}
              onChange={event => { setFiles(event.target.checked); setConfirmFiles('') }} />
            <span>Usuń trwale cały katalog <code>{p.path}</code> wraz ze wszystkimi plikami
              {p.engine === 'laravel' && !p.database ? ' i bazą SQLite' : ''}.</span>
          </label>
          {!allowFiles && <p className="text-xs text-muted-foreground">Usuwanie plików wymaga logowania hasłem w panelu DevStack.</p>}
          {p.deletion_pending && !purge && <p>Katalog projektu zostanie zachowany zgodnie z pierwszym potwierdzeniem.</p>}
          {(purge || p.database) && <p className="text-destructive">Bez kopii zapasowej usuniętych danych nie da się odzyskać.</p>}
          <label className="grid gap-1.5 font-medium">Wpisz identyfikator projektu {p.slug}
            <Input autoComplete="off" spellCheck={false} disabled={busy} value={confirmation}
              onChange={event => setConfirmation(event.target.value)} required />
          </label>
          {purge && <label className="grid gap-1.5 font-medium">Aby usunąć pliki, wpisz ponownie {p.slug}
            <Input autoComplete="off" spellCheck={false} disabled={busy} value={confirmFiles}
              onChange={event => setConfirmFiles(event.target.value)} required />
          </label>}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="destructive" disabled={busy || !valid}>
              <Trash2 />{busy ? 'Usuwanie…' : purge ? 'Usuń projekt i pliki' : 'Potwierdź usunięcie'}
            </Button>
            <Button variant="outline" type="button" disabled={busy} onClick={close}>Anuluj</Button>
          </div>
        </form>}
    </CardContent>
  </Card>
}
