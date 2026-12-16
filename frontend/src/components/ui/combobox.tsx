// Adapted from the shadcn/ui Base Nova combobox registry component (MIT).
import type { ComponentProps } from 'react'
import { Combobox as ComboboxPrimitive } from '@base-ui/react/combobox'
import { Check, ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

type Styled<Props> = Omit<Props, 'className'> & { className?: string }

export const Combobox = ComboboxPrimitive.Root

export function ComboboxInput({ className, triggerLabel, ...props }:
  Styled<ComponentProps<typeof ComboboxPrimitive.Input>> & { triggerLabel: string }) {
  return <ComboboxPrimitive.InputGroup data-slot="combobox-input-group" className="relative w-full min-w-0">
    <ComboboxPrimitive.Input data-slot="combobox-input" className={cn(
      'h-11 w-full min-w-0 appearance-none rounded-lg border border-input bg-background pl-3 pr-11 text-sm text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50',
      className,
    )} {...props} />
    <ComboboxPrimitive.Trigger data-slot="combobox-trigger" aria-label={triggerLabel} disabled={props.disabled}
      className="absolute inset-y-0 right-0 grid size-11 place-items-center rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50">
      <ChevronDown className="pointer-events-none size-4 text-muted-foreground" />
    </ComboboxPrimitive.Trigger>
  </ComboboxPrimitive.InputGroup>
}

export function ComboboxContent({ className, ...props }: Styled<ComponentProps<typeof ComboboxPrimitive.Popup>>) {
  return <ComboboxPrimitive.Portal>
    <ComboboxPrimitive.Positioner align="start" sideOffset={4} className="z-[60] w-[var(--anchor-width)] max-w-[var(--available-width)]">
      <ComboboxPrimitive.Popup data-slot="combobox-content"
        className={cn('rounded-lg border bg-card text-sm text-card-foreground shadow-lg', className)} {...props} />
    </ComboboxPrimitive.Positioner>
  </ComboboxPrimitive.Portal>
}

export function ComboboxList({ className, ...props }: Styled<ComponentProps<typeof ComboboxPrimitive.List>>) {
  return <ComboboxPrimitive.List data-slot="combobox-list" className={cn(
    'max-h-[min(14rem,var(--available-height))] scroll-py-1 overflow-y-auto overscroll-contain p-1 empty:hidden',
    className,
  )} {...props} />
}

export function ComboboxItem({ className, children, ...props }: Styled<ComponentProps<typeof ComboboxPrimitive.Item>>) {
  return <ComboboxPrimitive.Item data-slot="combobox-item" className={cn(
    'flex min-h-11 cursor-pointer items-center justify-between gap-2 rounded-md px-2 py-1 wrap-anywhere data-highlighted:bg-secondary',
    className,
  )} {...props}>
    {children}
    <ComboboxPrimitive.ItemIndicator className="shrink-0"><Check className="size-4" /></ComboboxPrimitive.ItemIndicator>
  </ComboboxPrimitive.Item>
}

export function ComboboxEmpty({ className, ...props }: Styled<ComponentProps<typeof ComboboxPrimitive.Empty>>) {
  return <ComboboxPrimitive.Empty data-slot="combobox-empty"
    className={cn('p-3 text-muted-foreground empty:hidden', className)} {...props} />
}
