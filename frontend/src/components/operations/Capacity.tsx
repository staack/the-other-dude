import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { metricsApi } from '@/lib/api'
import { bucketMs, samples, forecast, type Point } from './forecast'

type Device = { id: string; hostname: string }
const input = 'rounded-sm border border-border-default bg-panel p-2 max-w-full text-sm'

export function Capacity({
  tenant,
  devices,
  asOf,
}: {
  tenant: string
  devices: Device[]
  asOf: string
}) {
  const [open, setOpen] = useState(false)
  const [id, setId] = useState('')
  return (
    <details
      onToggle={(e) => setOpen(e.currentTarget.open)}
      className="rounded-sm border border-border-default bg-panel p-4"
    >
      <summary className="cursor-pointer font-medium">Capacity forecast</summary>
      {open && (
        <>
          <p className="my-3 text-xs text-text-secondary">
            Estimate when daily averages will reach 90% using the last 28 days. Coverage measures
            available six-hour buckets. Gaps and erratic trends can prevent estimates.
          </p>
          <label className="flex flex-wrap items-center gap-2 text-sm">
            Device
            <select className={input} value={id} onChange={(e) => setId(e.target.value)}>
              <option value="">Choose a device</option>
              {devices.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.hostname}
                </option>
              ))}
            </select>
          </label>
          {devices.some((d) => d.id === id) && (
            <Trends key={id} tenant={tenant} id={id} asOf={asOf} />
          )}
        </>
      )}
    </details>
  )
}

function Trends({ tenant, id, asOf }: { tenant: string; id: string; asOf: string }) {
  const [iface, setIface] = useState('')
  const [speed, setSpeed] = useState('')
  const end = Math.floor(Date.parse(asOf) / bucketMs) * bucketMs
  const from = new Date(end - samples * bucketMs).toISOString()
  const to = new Date(end).toISOString()
  const key = ['capacity', tenant, id, end]
  const health = useQuery({
    queryKey: [...key, 'health'],
    queryFn: () => metricsApi.health(tenant, id, from, to),
  })
  const list = useQuery({
    queryKey: [...key, 'interfaces'],
    queryFn: () => metricsApi.interfaceList(tenant, id),
  })
  const traffic = useQuery({
    queryKey: [...key, 'rates', iface],
    enabled: !!iface,
    queryFn: () => metricsApi.interfaces(tenant, id, from, to, iface),
  })
  const bps = Number(speed) * 1e6
  const valid = Number.isFinite(bps) && bps > 0
  const series: [string, Point[]][] = []
  for (const [label, field] of [
    ['CPU', 'avg_cpu'],
    ['Memory', 'avg_mem_pct'],
    ['Disk', 'avg_disk_pct'],
  ] as const) {
    if (health.data)
      series.push([label, health.data.map((p) => ({ bucket: p.bucket, value: p[field] }))])
  }
  for (const [label, field] of [
    ['Receive', 'avg_rx_bps'],
    ['Transmit', 'avg_tx_bps'],
  ] as const) {
    if (valid && traffic.data)
      series.push([
        label,
        traffic.data
          .filter((p) => p.interface === iface)
          .map((p) => {
            const v = p[field]
            return { bucket: p.bucket, value: v === null ? null : (100 * v) / bps }
          }),
      ])
  }
  return (
    <>
      <div className="my-3 flex flex-wrap gap-3 items-center text-sm">
        <label>
          Interface{' '}
          <select
            className={input}
            value={iface}
            onChange={(e) => {
              setIface(e.target.value)
              setSpeed('')
            }}
          >
            <option value="">Skip bandwidth</option>
            {list.data?.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        {iface && (
          <label>
            Link capacity (Mbps){' '}
            <input
              className={input + ' w-28'}
              type="number"
              min="0"
              step="any"
              value={speed}
              onChange={(e) => setSpeed(e.target.value)}
            />
          </label>
        )}
      </div>
      {iface && !valid && <p>Enter a positive link capacity to include bandwidth.</p>}
      {(health.isLoading || traffic.isLoading) && <p role="status">Loading history…</p>}
      {health.isError && <p role="alert">Device history unavailable.</p>}
      {(list.isError || traffic.isError) && <p role="alert">Interface history unavailable.</p>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {series.map(([label, points]) => {
          const result = forecast(points, end)
          return (
            <div key={label} className="border-l-2 border-accent pl-3 py-1">
              <p className="text-xs text-text-secondary">
                {label} · {result.coverage}% coverage
              </p>
              <strong className="block my-1">{result.status}</strong>
              <span className="text-xs text-text-muted">
                {result.latest !== undefined
                  ? `Last daily mean ${result.latest.toFixed(1)}%`
                  : 'No daily mean'}
                {'fit' in result &&
                  typeof result.fit === 'number' &&
                  ` · Fit R² ${result.fit.toFixed(2)}`}
              </span>
            </div>
          )
        })}
      </div>
      <p className="mt-3 text-xs text-text-muted">
        Through {new Date(end).toLocaleString()}. Linear estimates assume recent usage trends
        continue. R² measures trend fit, not the probability of reaching the threshold.
      </p>
    </>
  )
}
