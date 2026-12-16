// Adapted from the shadcn/ui Base Nova dialog registry component (MIT).
import type { ComponentProps } from 'react'
import { Dialog as DialogPrimitive } from '@base-ui/react/dialog'
import { cn } from '@/lib/utils'

type Styled<Props> = Omit<Props, 'className'> & { className?: string }

export const Dialog = DialogPrimitive.Root

export function DialogClose(props: ComponentProps<typeof DialogPrimitive.Close>) {
  return <DialogPrimitive.Close data-slot="dialog-close" {...props} />
}

export function DialogContent({ className, ...props }: Styled<ComponentProps<typeof DialogPrimitive.Popup>>) {
  return <DialogPrimitive.Portal data-slot="dialog-portal">
    <DialogPrimitive.Backdrop data-slot="dialog-overlay" className="fixed inset-0 z-50 bg-black/50" />
    <DialogPrimitive.Popup data-slot="dialog-content" className={cn(
      'fixed inset-0 z-50 m-auto grid h-fit max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md gap-4 overflow-y-auto rounded-xl border bg-card p-4 text-sm text-card-foreground shadow-xl',
      className,
    )} {...props} />
  </DialogPrimitive.Portal>
}

export function DialogHeader({ className, ...props }: ComponentProps<'div'>) {
  return <div data-slot="dialog-header" className={cn('min-w-0 space-y-1', className)} {...props} />
}

export function DialogTitle({ className, ...props }: Styled<ComponentProps<typeof DialogPrimitive.Title>>) {
  return <DialogPrimitive.Title data-slot="dialog-title" className={cn('text-lg font-semibold', className)} {...props} />
}

export function DialogDescription({ className, ...props }: Styled<ComponentProps<typeof DialogPrimitive.Description>>) {
  return <DialogPrimitive.Description data-slot="dialog-description" className={cn('wrap-anywhere text-muted-foreground', className)} {...props} />
}

export function DialogFooter({ className, ...props }: ComponentProps<'div'>) {
  return <div data-slot="dialog-footer" className={cn('flex flex-wrap justify-end gap-2', className)} {...props} />
}
