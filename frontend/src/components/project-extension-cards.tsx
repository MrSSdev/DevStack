import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { Check, CircleMinus, TriangleAlert, X } from 'lucide-react'
import { ExtensionIcon, type ExtensionIconName } from '@/components/extension-view'
import {
  InstructionPreview, ProjectInstructionActions, instructionStatuses, shortcutStyle, timeLabel,
  useInstructionOperations, type Operation, type ProjectInstructionState,
} from '@/components/extension-instructions'
import { SharingForm, useSharing } from './paperclip-project'
import { GitHubProject, useGitHubProject } from './github-view'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { request } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { GitHubNotice } from '@/lib/notification-client'

type Slot = 'project-details' | 'project-mail' | 'project-create'
type Section = { id: string; label: string; kind: 'instructions' | 'mail' | 'browser' | 'paperclip' | 'github'; operations: Operation[] }
type CardDefinition = {
  id: string; title: string; icon: ExtensionIconName; slot: Slot; order: number; sections: Section[]
}
type ProjectExtension = {
  github?: boolean
  id: string; build: string; cards: CardDefinition[]; automatic: boolean
  local_mail: boolean; mailpit: string; tools: { id: string; installed: boolean; ready: boolean }[]
  instructions: { id: string; name: string }[]; project: ProjectInstructionState
}

const emptyExtensions: ProjectExtension[] = []

export function useProjectExtensions(slug: string | undefined, revision: number) {
  const [snapshot, setSnapshot] = useState<{ slug: string; extensions: ProjectExtension[] }>()
  const [reload, setReload] = useState(0)
  const refresh = useCallback(() => setReload(value => value + 1), [])

  useEffect(() => {
    if (!slug) { setSnapshot(undefined); return }
    const controller = new AbortController()
    const projectSlug = slug
    let timer: number
    async function read() {
      try {
        if (!document.hidden) {
          const value = await request<{ extensions: ProjectExtension[] }>(
            'GET', '/api/extensions/project-cards' + (projectSlug === '@create' ? '' : '/' + projectSlug), undefined, undefined,
            AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
          )
          if (!controller.signal.aborted) setSnapshot({ slug: projectSlug, extensions: value.extensions })
        }
      } catch {
        if (!controller.signal.aborted) setSnapshot({ slug: projectSlug, extensions: emptyExtensions })
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(read, 2000)
      }
    }
    void read()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [slug, revision, reload])
  const resolved = !!slug && snapshot?.slug === slug
  return { extensions: resolved ? snapshot.extensions ?? emptyExtensions : emptyExtensions, resolved, refresh }
}

function InstructionDialog({ extension, card, instruction, close }: {
  extension: ProjectExtension; card: CardDefinition; instruction: { id: string; name: string }; close: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const dialog = ref.current
    if (dialog && !dialog.open) dialog.showModal()
  }, [])
  const query = new URLSearchParams({ project: extension.project.id, card: card.id })
  const url = '/api/extensions/' + extension.id + '/instructions/' + instruction.id + '?' + query
  return <dialog ref={ref} aria-labelledby={id} onClose={close}
    className="m-auto w-[calc(100%-1.5rem)] max-w-2xl rounded-xl border bg-card p-3 text-card-foreground shadow-lg backdrop:bg-black/50">
    <div className="flex items-center justify-between gap-2">
      <h2 id={id} className="min-w-0 text-sm font-semibold wrap-anywhere">{instruction.name}</h2>
      <Button type="button" size="icon" variant="ghost" className={shortcutStyle} aria-label="Zamknij podgląd"
        onClick={() => ref.current?.close()}><X /></Button>
    </div>
    <InstructionPreview key={extension.build} url={url} build={extension.build} />
  </dialog>
}

function instructionStatus(name: string, project: ProjectInstructionState, automatic: boolean) {
  const result = project.results[name]
  if (project.conflicts.includes(name)) return 'conflict'
  if (project.manual.includes(name)) return 'manual'
  if (result === 'linked' || result === 'error') return result
  if (!automatic || !project.automatic) return 'disabled'
  return project.status === 'pending' ? 'pending' : 'selected'
}


type Status = 'ready' | 'inactive' | 'problem'

function toolStatus(extension: ProjectExtension, kind: Section['kind']): Status {
  const ids = kind === 'browser' ? ['playwright-test', 'playwright-cli'] : ['devstack-mail']
  const rows = ids.map(id => extension.tools.find(tool => tool.id === id))
  const skill = kind === 'browser' ? 'devstack-playwright' : 'devstack-mail'
  const state = instructionStatus(skill, extension.project, extension.automatic)
  if (state === 'conflict' || state === 'error' || ['error', 'unsafe_directory', 'directory_changed', 'missing'].includes(extension.project.status)) return 'problem'
  if (kind === 'mail' && !extension.local_mail) return 'inactive'
  if (!rows.every(tool => tool?.installed && tool.ready) || kind === 'mail' && extension.mailpit !== 'active') return 'problem'
  return 'ready'
}

function ToolDetail({ extension, card, kind }: { extension: ProjectExtension; card: CardDefinition; kind: Section['kind'] }) {
  const [preview, setPreview] = useState<string>()
  const project = extension.project
  const mail = kind === 'mail'
  const tools = extension.tools.filter(item => mail ? item.id === 'devstack-mail' : item.id.startsWith('playwright-'))
  const instructions = extension.instructions.filter(item => mail ? item.id === 'devstack-mail' :
    item.id !== 'devstack-mail' && (item.id === 'devstack-playwright' || project.manual.includes(item.id) || item.id in project.results))
  const selected = instructions.find(item => item.id === preview)
  const status = toolStatus(extension, kind)
  return <div className="space-y-2 text-xs">
    <div className="flex flex-wrap gap-x-4 gap-y-1">
      {tools.map(tool => <p key={tool.id}>{tool.id === 'playwright-test' ? 'Playwright Test' : tool.id === 'playwright-cli' ? 'Playwright CLI' : 'DevStack Mail'} · {tool.installed ? 'Zainstalowano' : 'Brak instalacji'}</p>)}
      {!mail && <p>Chromium · {tools.some(tool => tool.ready) ? 'Dostępny' : 'Nie potwierdzono'}</p>}
      {mail && <><p>Mailpit · {extension.mailpit === 'active' ? 'Działa' : extension.mailpit === 'not-installed' ? 'Brak instalacji' : extension.mailpit === 'inactive' ? 'Zatrzymany' : 'Nie potwierdzono działania'}</p>
        <p>Lokalna poczta · {extension.local_mail ? 'Skonfigurowana' : 'Nie skonfigurowano dla projektu'}</p></>}
    </div>
    <p>{status === 'ready' ? 'Narzędzia dostępne' : status === 'inactive' ? 'Poczta lokalna jest wyłączona dla projektu.' : 'Sprawdź narzędzia i synchronizację instrukcji.'}
      {mail && ' Lokalna poczta projektu jest niezależna od prywatnej skrzynki sesji Paperclip.'}</p>
    {instructions.map(item => project.wanted[item.id] && <p key={item.id}>{project.wanted[item.id]}</p>)}
    {instructions.map(item => {
      const shown = item.id in project.wanted || project.manual.includes(item.id) || ['linked', 'conflict', 'error'].includes(project.results[item.id])
      return shown ? <button type="button" className="mr-2 min-h-9 rounded-md border px-2 hover:bg-secondary" key={item.id} onClick={() => setPreview(item.id)}>
        {item.name} · {instructionStatuses[instructionStatus(item.id, project, extension.automatic)]} · Podgląd
      </button> : <p key={item.id}>Instrukcja nieprzypisana</p>
    })}
    {['error', 'unsafe_directory', 'directory_changed', 'missing'].includes(project.status) &&
      <p className="text-destructive">{instructionStatuses[project.status]}</p>}
    {project.pending && <p role="status">Oczekuje na synchronizację</p>}
    {!extension.automatic && <p>Automatyzacja wyłączona dla rozszerzenia.</p>}
    {project.conflicts.length > 0 && <p>Konflikty · {project.conflicts.join(', ')}</p>}
    <p className="text-muted-foreground">Ostatnia synchronizacja · {project.last_sync ? timeLabel(project.last_sync) : 'Brak potwierdzenia'}</p>
    {selected && <InstructionDialog extension={extension} card={card} instruction={selected} close={() => setPreview(undefined)} />}
  </div>
}

type Sharing = ReturnType<typeof useSharing>
type Placement = {
  sharing: Sharing; name: string; eligible?: boolean
  githubNotice?: GitHubNotice; handledNotice?: (notice: GitHubNotice) => void
}

function ProjectExtensionCard({ extension, card, csrf, refresh, sharing, name, eligible, githubNotice, handledNotice }: Placement & {
  extension: ProjectExtension; card: CardDefinition; csrf: string; refresh: () => void
}) {
  const title = useId()
  const detail = useId()
  const [open, setOpen] = useState<string>()
  const [openedRequest, setOpenedRequest] = useState<string>()
  const githubButton = useRef<HTMLButtonElement>(null)
  const { send, pending } = useInstructionOperations(csrf, refresh)
  const instructions = card.sections.find(section => section.kind === 'instructions')
  const create = card.slot === 'project-create'
  const sections = card.sections.filter(section => section.kind !== 'instructions')
  const current = sections.find(item => item.id === open)
  const github = useGitHubProject(card.slot === 'project-details' && sections.some(item => item.kind === 'github')
    ? extension.project.slug : undefined, current?.kind === 'github')
  const githubSection = card.slot === 'project-details' && extension.id === 'devstack-tools'
    ? sections.find(item => item.kind === 'github')?.id : undefined
  useEffect(() => {
    if (!githubSection || !githubNotice || githubNotice.slug !== extension.project.slug) return
    setOpen(githubSection)
    setOpenedRequest(githubNotice.id)
    github.refresh()
    handledNotice?.(githubNotice)
    githubButton.current?.focus({ preventScroll: true })
    githubButton.current?.scrollIntoView({ block: 'center' })
  }, [githubNotice, githubSection, extension.project?.slug, github.refresh, handledNotice])
  const view = sharing.snapshot
  const paperclip: Status = view.state !== 'ready' || view.cap?.draining ? 'problem' :
    !view.remote || view.cap?.profile === 'none' || view.gate === 'off' ? 'inactive' :
    view.grant === 'authorized' ? 'ready' : view.grant === 'inactive' ? 'inactive' : 'problem'
  const actions = (automatic: boolean) => instructions && <ProjectInstructionActions compact project={extension.project}
    operations={instructions.operations.filter(item => automatic === (item === 'set_automatic'))}
    pending={pending} send={data => { void send(extension.id, { ...data, card: card.id }) }} />
  const body = <>
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-1">
      <h3 id={title} className="flex items-center gap-1.5 text-sm font-semibold wrap-anywhere"><ExtensionIcon name={card.icon} />{card.title}</h3>
      {actions(true)}
    </div>
    {create ? <SharingForm create sharing={sharing} name={name} eligible={eligible} csrf={csrf} /> :
      <div className="flex min-w-0 flex-wrap gap-1.5">{sections.map(section => {
        const status = section.kind === 'paperclip' ? paperclip : section.kind === 'github' ? github.status : toolStatus(extension, section.kind)
        const description = section.kind === 'github' && github.data?.pending && !github.failed ? 'Oczekuje na zgodę' :
          status === 'ready' ? section.kind === 'github' ? 'Przypisano repozytoria' : 'Dostępne' :
          status === 'inactive' ? 'Nieaktywne' : 'Wymaga sprawdzenia'
        const Icon = status === 'ready' ? Check : status === 'problem' ? TriangleAlert : CircleMinus
        return <button key={section.id} type="button" aria-expanded={open === section.id} aria-controls={detail}
          ref={section.kind === 'github' ? githubButton : undefined}
          onClick={() => { setOpenedRequest(undefined); setOpen(value => value === section.id ? undefined : section.id) }}
          className={cn('inline-flex min-h-8 max-w-full items-center gap-1 rounded-full px-2.5 text-xs font-medium hover:underline aria-expanded:ring-1 pointer-coarse:min-h-10',
            status === 'ready' ? 'bg-emerald-500/10 text-emerald-800 dark:text-emerald-300' :
              status === 'problem' ? 'bg-orange-500/10 text-orange-800 dark:text-orange-300' : 'bg-secondary text-muted-foreground')}>
          <Icon aria-hidden className="size-3.5 shrink-0" />{section.label}
          <span className="sr-only"> · {description}</span>
        </button>
      })}</div>}
    <div id={detail} hidden={!current && sections.length > 0} className="space-y-2 border-t pt-2">
      {current?.kind === 'paperclip' ? <SharingForm sharing={sharing} name={name} csrf={csrf} /> :
        current?.kind === 'github' ? <GitHubProject slug={extension.project.slug} csrf={csrf} project={github}
          openedRequest={openedRequest} dismissRequest={() => setOpenedRequest(undefined)} /> :
        (current || !sections.length) && <>
          {current ? <ToolDetail key={current.id} extension={extension} card={card} kind={current.kind} /> :
            (['browser', 'mail'] as const).map(kind => <ToolDetail key={kind} extension={extension} card={card} kind={kind} />)}
          <div className="flex flex-wrap items-center gap-2 text-xs">{actions(false)}Synchronizacja instrukcji projektu</div>
        </>}
    </div>
  </>
  const className = 'min-w-0 space-y-2 px-3 py-2'
  return card.slot === 'project-mail' ? <section aria-labelledby={title} className={className}>{body}</section> :
    <Card role="region" aria-labelledby={title} className={className}>{body}</Card>
}

export function hasSection(extensions: ProjectExtension[], slot: Slot, kind: Section['kind']) {
  return extensions.some(extension => extension.cards.some(card => card.slot === slot && card.sections.some(section => section.kind === kind)))
}

export function ProjectExtensionCards({ slot, extensions, csrf, refresh, ...placement }: Placement & {
  slot: Slot; extensions: ProjectExtension[]; csrf: string; refresh: () => void
}) {
  const cards = extensions.flatMap(extension => extension.cards
    .filter(card => card.slot === slot).map(card => ({ extension, card })))
  cards.sort((a, b) => a.card.order - b.card.order || a.extension.id.localeCompare(b.extension.id) || a.card.id.localeCompare(b.card.id))
  return <>{cards.map(({ extension, card }) =>
    <ProjectExtensionCard key={(extension.project?.id ?? slot) + '/' + extension.id + '/' + card.id}
      extension={extension} card={card} csrf={csrf} refresh={refresh} {...placement} />,
  )}</>
}
