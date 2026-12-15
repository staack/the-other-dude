import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { metricsApi, type FleetDevice } from '@/lib/api'
import { contact, samples } from './data'

const clock = (t: number) => new Date(t).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })

export function Scope({ device, user }: { device: FleetDevice; user: string }) {
  const [hours, setHours] = useState<1 | 6 | 24>(1)
  const [end, setEnd] = useState(Date.now)
  const [choice, setChoice] = useState('')
  const tenant = device.tenant_id
  const key = ['operations', user, tenant, device.id]
  const startISO = new Date(end - hours * 3_600_000).toISOString()
  const endISO = new Date(end).toISOString()
  const health = useQuery({
    queryKey: [...key, 'health', hours, end],
    queryFn: () => metricsApi.health(tenant, device.id, startISO, endISO),
  })
  const interfaces = useQuery({
    queryKey: [...key, 'interfaces'],
    queryFn: () => metricsApi.interfaceList(tenant, device.id),
  })
  const iface = interfaces.data?.includes(choice) ? choice : interfaces.data?.[0]
  const traffic = useQuery({
    queryKey: [...key, 'bandwidth', hours, end, iface],
    queryFn: () => metricsApi.interfaces(tenant, device.id, startISO, endISO, iface),
    enabled: !!iface,
  })
  const rows = samples(hours, end, health.data ?? [], traffic.data?.filter((p) => p.interface === iface) ?? [])
  return (
    <section className="bg-panel rounded-lg border">
      <div className="flex gap-3 flex-wrap items-center p-5">
        <h1 className="text-2xl">Scope</h1>
        <span className="text-text-muted mr-auto">Through {contact(endISO)}</span>
        <select aria-label="Interface" className="rounded-md border px-3 py-2 bg-sidebar max-w-full"
          disabled={!iface} value={iface ?? ''} onChange={(e) => setChoice(e.target.value)}>
          {!iface && <option value="">No interface</option>}
          {interfaces.data?.map((name) => <option key={name}>{name}</option>)}
        </select>
        <div className="flex gap-1">
          {([1, 6, 24] as const).map((h) => <button key={h} className="px-3 py-2 rounded-md aria-pressed:bg-accent-soft aria-pressed:text-accent"
            aria-pressed={h === hours} onClick={() => setHours(h)}>{h}h</button>)}
        </div>
        <button className="border rounded-md px-3 py-2" onClick={() => setEnd(Date.now())}>Refresh</button>
      </div>
      {([['Health', 'CPU', 'Memory', '%'], ['Traffic', 'RX', 'TX', 'Mbps']] as const).map(([title, a, b, unit]) => {
        const error = a === 'CPU' ? health.isError : interfaces.isError || traffic.isError
        const loading = a === 'CPU' ? health.isPending : interfaces.isPending || (iface && traffic.isPending)
        return <div className="p-5 border-t" key={title}>
          <div className="flex gap-4 items-center mb-4">
            <h2 className="text-xl">{title}</h2>
            <span className="text-accent font-semibold">{a}</span>
            <span className="text-chart-2 font-semibold">{b}</span>
            <span className="text-text-muted ml-auto">{unit}</span>
          </div>
          {error ? <p role="alert">Could not load {title.toLowerCase()}.</p> : loading ? <p>Loading…</p>
            : !rows.some((r) => r[a] != null || r[b] != null) ? <p>No samples in this interval.</p> :
            <ResponsiveContainer width="100%" height={225}>
              <LineChart data={rows} syncId="operations" margin={{ right: 24, top: 10 }}>
                <CartesianGrid stroke="hsl(var(--border-subtle))" />
                <XAxis dataKey="time" tickFormatter={clock} minTickGap={36} stroke="hsl(var(--text-muted))" fontSize={11} />
                <YAxis width={48} domain={[0, unit === '%' ? 100 : 'auto']} stroke="hsl(var(--text-muted))" fontSize={11} />
                <Tooltip labelFormatter={(v) => clock(Number(v))} contentStyle={{ background: 'hsl(var(--panel))', borderColor: 'hsl(var(--border))' }} />
                {[a, b].map((name, i) => <Line key={name} dataKey={name} unit={unit} isAnimationActive={false}
                  stroke={i ? 'hsl(var(--chart-2))' : 'hsl(var(--accent))'} strokeWidth={2} dot={{ r: 1.5 }} connectNulls={false} />)}
              </LineChart>
            </ResponsiveContainer>}
        </div>
      })}
    </section>
  )
}
