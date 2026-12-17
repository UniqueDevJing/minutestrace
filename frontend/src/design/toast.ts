/**
 * Global toast queue.
 *
 * Every asynchronous action reports its outcome here, so a failed write is
 * never silent.  The queue is a module-level ref: any view can push a
 * toast without prop drilling.
 */
import { ref } from 'vue'

export type ToastTone = 'info' | 'success' | 'error' | 'warning'

export interface ToastItem {
  id: number
  tone: ToastTone
  title: string
  detail?: string
}

const items = ref<ToastItem[]>([])
let nextId = 1

export function useToasts() {
  return { toasts: items }
}

export function dismissToast(id: number) {
  items.value = items.value.filter((item) => item.id !== id)
}

export function pushToast(tone: ToastTone, title: string, detail?: string): number {
  const id = nextId++
  items.value = [...items.value, { id, tone, title, detail }]
  // Errors stay long enough to be read and copied.
  window.setTimeout(() => dismissToast(id), tone === 'error' ? 9000 : 4500)
  return id
}

export const toast = {
  info: (title: string, detail?: string) => pushToast('info', title, detail),
  success: (title: string, detail?: string) => pushToast('success', title, detail),
  warning: (title: string, detail?: string) => pushToast('warning', title, detail),
  error: (title: string, detail?: string) => pushToast('error', title, detail),
}
