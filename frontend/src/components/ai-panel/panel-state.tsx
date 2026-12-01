import type { ReactNode } from 'react'
import { Badge } from '@/components/ui/badge'

export type UnavailableRead =
  | { state: 'loading' | 'offline' | 'unknown' }
  | { state: 'error'; message?: string }

export type PanelRead<T> = { state: 'ready'; value: T } | UnavailableRead
export type PanelList<T> = PanelRead<readonly T[]>

const availabilityLabels = {
  loading: 'Odczytywanie…',
  offline: 'Poza siecią',
  unknown: 'Stan nieznany',
  error: 'Błąd odczytu',
  ready: 'Gotowe',
}

export function PanelMessage({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <p role={error ? 'alert' : 'status'} className="wrap-anywhere text-sm text-muted-foreground">{children}</p>
}

export function ReadNotice({ read }: { read: UnavailableRead }) {
  return <PanelMessage error={read.state === 'error'}>
    {read.state === 'error' ? read.message ?? 'Nie udało się odczytać danych.' : availabilityLabels[read.state]}
  </PanelMessage>
}

export function StateBadge({ children, ready = false }: { children: ReactNode; ready?: boolean }) {
  return <Badge className={ready
    ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950 dark:text-emerald-300'
    : undefined}>{children}</Badge>
}

export function AvailabilityBadge({ state }: { state: keyof typeof availabilityLabels }) {
  return <StateBadge ready={state === 'ready'}>{availabilityLabels[state]}</StateBadge>
}
