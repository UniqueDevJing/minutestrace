/**
 * Confirmation gate for destructive actions.
 *
 * The archive button used to fire the request immediately.  Now every
 * destructive action goes through confirmAction() and only proceeds when the
 * person confirms.
 */
import { ref } from 'vue'

export interface ConfirmRequest {
  title: string
  message: string
  confirmLabel?: string
  danger?: boolean
}

interface ConfirmState extends ConfirmRequest {
  resolve: (confirmed: boolean) => void
}

const state = ref<ConfirmState | null>(null)

export function useConfirmDialog() {
  return { confirmState: state }
}

export function confirmAction(request: ConfirmRequest): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    state.value = { ...request, resolve }
  })
}

export function resolveConfirm(confirmed: boolean) {
  const current = state.value
  state.value = null
  current?.resolve(confirmed)
}
