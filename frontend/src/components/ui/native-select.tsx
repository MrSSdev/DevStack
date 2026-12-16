// Adapted from the shadcn/ui Base Nova native select registry component (MIT).
import type { ComponentProps } from 'react'
import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

export function NativeSelect({ className, ...props }: ComponentProps<'select'>) {
  return <div data-slot="native-select-wrapper" className="relative w-full min-w-0">
    <select data-slot="native-select" className={cn(
      'h-11 w-full min-w-0 appearance-none rounded-lg border border-input bg-background pl-3 pr-11 text-sm text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50',
      className,
    )} {...props} />
    <ChevronDown data-slot="native-select-icon" aria-hidden="true"
      className="pointer-events-none absolute top-1/2 right-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
  </div>
}

export function NativeSelectOption({ className, ...props }: ComponentProps<'option'>) {
  return <option data-slot="native-select-option" className={cn('bg-[Canvas] text-[CanvasText]', className)} {...props} />
}
