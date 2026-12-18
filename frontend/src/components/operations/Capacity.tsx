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
  const [target, setTarget] = useState(90)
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
            Estimate when daily averages will reach {target}% using the last 28 days. Coverage
            measures available six-hour buckets. Gaps and erratic trends can prevent estimates.
          </p>
          <div className="flex flex-wrap items-center gap-4">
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
            <label className="flex items-center gap-2 text-sm">
              Planning threshold
              <select
                className={input}
                value={target}
                onChange={(e) => setTarget(Number(e.target.value))}
              >
                {[60, 65, 70, 75, 80, 85, 90, 95, 100].map((v) => (
                  <option key={v} value={v}>
                    {v}%
                  </option>
                ))}
              </select>
            </label>
          </div>
          {devices.some((d) => d.id === id) && (
            <Trends target={target} key={id} tenant={tenant} id={id} asOf={asOf} />
          )}
        </>
      )}
    </details>
  )
}

function Trends({
  target,
  tenant,
  id,
  asOf,
}: {
  target: number
  tenant: string
  id: string
  asOf: string
}) {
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
          const result = forecast(points, end, target)
          return (
            <div key={label} className="border-l-2 border-accent pl-3 py-1">
              <p className="text-xs text-text-secondary">
                {label} · {result.coverage}% coverage
              </p>
              <strong className="block my-1">{result.status}</strong>
              <History label={label} daily={result.daily} target={target} />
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
        Bars show daily averages from oldest to newest. Blank days lack coverage. The dashed line
        marks {target}%. Through {new Date(end).toLocaleString()}. Linear estimates assume recent
        usage trends continue. R² measures trend fit, not the probability of reaching the threshold.
      </p>
    </>
  )
}

function History({
  daily,
  target,
  label,
}: {
  daily: { x: number; y: number }[]
  target: number
  label: string
}) {
  if (!daily.length) return null
  const scale = Math.max(100, ...daily.map((d) => d.y))
  const y = (v: number) => 48 - (46 * v) / scale
  return (
    <svg
      role="img"
      aria-label={`${label}, 28 days, ${daily.length} daily averages, target ${target}%`}
      viewBox="0 0 224 50"
      preserveAspectRatio="none"
      className="my-2 h-14 w-full"
    >
      {daily.map((d) => (
        <rect
          key={d.x}
          x={d.x * 8 + 1}
          width="6"
          y={y(d.y)}
          height={Math.max(0.6, 48 - y(d.y))}
          className={d.y >= target ? 'fill-warning' : 'fill-accent'}
        >
          <title>{`Day ${d.x + 1} · ${d.y.toFixed(1)}%`}</title>
        </rect>
      ))}
      <path d={`M0 ${y(target)} H224`} stroke="currentColor" strokeDasharray="3 3" fill="none" />
    </svg>
  )
}
