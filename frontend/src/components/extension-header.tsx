import { PageHeader } from './page-header'
import { Button } from './ui/button'

export function ExtensionHeader<T extends string>({ title, sections, selected, onSelect }: {
  title: string
  sections: readonly { id: T; label: string }[]
  selected: T
  onSelect: (id: T) => void
}) {
  return <PageHeader title={title} actions={
    <nav aria-label="Sekcje rozszerzenia" className="flex flex-wrap gap-1">
      {sections.map(item => <Button key={item.id} size="sm" aria-pressed={selected === item.id}
        variant={selected === item.id ? 'default' : 'ghost'} onClick={() => onSelect(item.id)}>{item.label}</Button>)}
    </nav>
  } />
}
