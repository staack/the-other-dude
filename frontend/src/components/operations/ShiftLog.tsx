import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { alertsApi } from '@/lib/alertsApi'
import type { FleetDevice } from '@/lib/api'
import { contact } from './data'

export function ShiftLog({ device, user }: { device: FleetDevice; user: string }) {
  const [selected, select] = useState('')
  const [copyStatus, setCopyStatus] = useState('')
  const { data, isPending, isError } = useQuery({
    queryKey: ['alert-events', user, device.tenant_id, device.id, 'shift'],
    queryFn: () => alertsApi.getAlerts(device.tenant_id, { device_id: device.id, per_page: 50 }),
    refetchInterval: 30_000,
  })
  const events = data?.items.filter((e) => e.tenant_id === device.tenant_id && e.device_id === device.id) ?? []
  const current = events.find((e) => e.id === selected) ?? events[0]
  return (
    <section className="border rounded-lg bg-panel grid lg:grid-cols-[3fr_2fr]">
      <div className="min-w-0">
        <h1 className="text-2xl p-5">Shift log <span className="text-sm font-normal tracking-normal text-text-muted">Latest 50 alerts</span></h1>
        {isPending ? <p className="p-5">Loading alerts…</p> : isError ? <p className="p-5" role="alert">Could not load alerts.</p>
          : !current && <p className="p-5">No recorded alerts for this device.</p>}
        <div className="max-h-[60vh] overflow-auto">
          {events.map((event) => (
            <button type="button" key={event.id} aria-pressed={current === event}
              onClick={() => { select(event.id); setCopyStatus('') }}
              className="w-full text-left border-t p-5 hover:bg-elevated aria-pressed:bg-accent-soft block">
              <span className="flex flex-wrap gap-2 text-xs font-mono text-text-muted">
                {contact(event.fired_at)}
                <span className={event.status === 'resolved' ? 'text-success' : 'text-error'}>{event.status} · {event.severity}</span>
              </span>
              <strong className="block my-1">{event.rule_name ?? event.metric ?? 'Device alert'}</strong>
              <span className="text-text-secondary break-words">{event.message}</span>
            </button>
          ))}
        </div>
      </div>
      {current && <aside className="border-t lg:border-t-0 lg:border-l p-5 space-y-4 min-w-0">
        <h2 className="text-xl">Handoff</h2>
        <p className="break-words">{device.hostname} · {device.ip_address}</p>
        <p>Fired {contact(current.fired_at)}</p>
        {current.resolved_at && <p>Resolved {contact(current.resolved_at)}</p>}
        {current.metric && <p>{current.metric} · {current.value ?? '—'} · threshold {current.threshold ?? '—'}</p>}
        <form key={current.id} onSubmit={async (event) => {
          event.preventDefault()
          const field = event.currentTarget.elements.namedItem('note') as HTMLTextAreaElement
          try {
            if (navigator.clipboard) {
              await navigator.clipboard.writeText(field.value)
            } else {
              // HTTP lab portals lack the async clipboard API.
              field.select()
              if (!document.execCommand('copy')) throw new Error('Copy unavailable')
            }
            setCopyStatus('Copied')
          } catch {
            field.select()
            setCopyStatus('Text selected. Use your browser’s Copy command.')
          }
        }}>
          <label>Draft · local to this view
            <textarea name="note" rows={6} className="block bg-sidebar w-full border rounded-md p-3 my-3"
              onChange={() => setCopyStatus('')}
              defaultValue={[device.hostname, current.fired_at, current.status, current.rule_name, current.message].filter(Boolean).join(' · ')} />
          </label>
          <button className="px-4 py-2 rounded-md bg-accent text-primary-foreground">Copy handoff</button>
          <span role="status" className="ml-3">{copyStatus}</span>
        </form>
      </aside>}
    </section>
  )
}
