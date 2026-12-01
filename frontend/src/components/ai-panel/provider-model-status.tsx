import { useId } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { AvailabilityBadge, PanelMessage, ReadNotice, type PanelList, type UnavailableRead } from './panel-state'

export type AiModel = {
  id: string
  name: string
} & ({ state: 'ready' } | UnavailableRead)

export type AiProvider = {
  id: string
  name: string
} & ({ state: 'ready'; models: PanelList<AiModel> } | UnavailableRead)

function ModelList({ models }: { models: PanelList<AiModel> }) {
  if (models.state !== 'ready') return <ReadNotice read={models} />
  if (!models.value.length) return <PanelMessage>Brak modeli u tego dostawcy.</PanelMessage>
  return <ul aria-label="Modele" className="divide-y rounded-md border px-3">
    {models.value.map(model => <li key={model.id} className="space-y-1 py-2">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <span className="min-w-0 wrap-anywhere text-sm">{model.name}</span>
        <AvailabilityBadge state={model.state} />
      </div>
      {model.state === 'error' && model.message && <PanelMessage error>{model.message}</PanelMessage>}
    </li>)}
  </ul>
}

export function ProviderModelStatus({ providers }: { providers: PanelList<AiProvider> }) {
  const titleId = useId()
  return <section aria-labelledby={titleId} className="min-w-0">
    <Card>
      <CardHeader><CardTitle id={titleId} aria-level={2}>Dostawcy i modele</CardTitle></CardHeader>
      <CardContent>
        {providers.state !== 'ready' ? <ReadNotice read={providers} /> : providers.value.length === 0
          ? <PanelMessage>Brak dostawców.</PanelMessage>
          : <ul className="grid items-start gap-3 sm:grid-cols-2">
            {providers.value.map(provider => <li key={provider.id} className="min-w-0 space-y-2 rounded-md border bg-secondary/40 p-3">
              <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                <h3 className="min-w-0 wrap-anywhere text-sm font-medium">{provider.name}</h3>
                <AvailabilityBadge state={provider.state} />
              </div>
              {provider.state === 'ready' && <ModelList models={provider.models} />}
              {provider.state === 'error' && provider.message && <PanelMessage error>{provider.message}</PanelMessage>}
            </li>)}
          </ul>}
      </CardContent>
    </Card>
  </section>
}
