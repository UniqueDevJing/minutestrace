import { ref } from 'vue'
import { api } from '../api'

export interface JobUpdate {
  id: number
  kind: string
  status: string
  progress: number
  attempt: number
  max_attempts: number
  error?: string | null
  updated_at?: string
  meeting_id?: number
  signature?: string
}

/**
 * The live view of the background jobs.
 *
 * The browser cannot put an `Authorization` header on an `EventSource`, so
 * the stream is authenticated with a single-use ticket: the client asks for
 * one over the normal API and then opens the stream with it.
 *
 * A dropped connection is re-established from a *fresh* ticket rather than
 * from the old one, because the ticket is single-use.
 */
export function useJobStream(onJobs: (jobs: JobUpdate[]) => void) {
  const connected = ref(false)
  const lastEventAt = ref<string | null>(null)
  let source: EventSource | null = null
  let retryTimer: number | undefined
  let disposed = false

  function close() {
    source?.close()
    source = null
  }

  async function connect() {
    if (disposed) return
    close()
    try {
      const { ticket } = await api<{ ticket: string }>('/meeting-center/events-ticket', { method: 'POST' })
      if (disposed) return
      source = new EventSource(
        `/minutestrace/api/meeting-center/events?ticket=${encodeURIComponent(ticket)}`,
      )
      source.addEventListener('ready', () => {
        connected.value = true
      })
      source.addEventListener('jobs', (event) => {
        try {
          const payload = JSON.parse((event as MessageEvent).data)
          lastEventAt.value = new Date().toISOString()
          onJobs((payload.jobs || []) as JobUpdate[])
        } catch {
          // A malformed frame must not tear down a working stream.
        }
      })
      source.onerror = () => {
        connected.value = false
        close()
        if (!disposed) retryTimer = window.setTimeout(() => { void connect() }, 3000)
      }
    } catch {
      connected.value = false
      if (!disposed) retryTimer = window.setTimeout(() => { void connect() }, 5000)
    }
  }

  function stop() {
    disposed = true
    window.clearTimeout(retryTimer)
    close()
  }

  return { connected, lastEventAt, connect, stop }
}
