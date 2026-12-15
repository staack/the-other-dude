import type { FleetDevice, HealthMetricPoint, InterfaceMetricPoint } from '@/lib/api'

export function tenantDevices(rows: FleetDevice[], tenant: string) {
  return rows.filter((d) => d.tenant_id === tenant)
}

export function percent(n: number | null) {
  return n == null ? '—' : n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + '%'
}

export function contact(timestamp: string | null) {
  return timestamp ? new Date(timestamp).toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
  }) : '—'
}

// Mirror the range-dependent time_bucket intervals in backend/app/routers/metrics.py.
// Materialize missing buckets so the chart never draws through a telemetry gap.
export function samples(hours: 1 | 6 | 24, end: number, health: HealthMetricPoint[], traffic: InterfaceMetricPoint[]) {
  const interval = (hours === 1 ? 1 : hours === 6 ? 5 : 15) * 60_000
  const first = Math.floor((end - hours * 3_600_000) / interval) * interval
  const cpu = new Map(health.map((p) => [Date.parse(p.bucket), p]))
  const links = new Map(traffic.map((p) => [Date.parse(p.bucket), p]))
  const rows = []
  for (let t = first; t <= end; t += interval) {
    const h = cpu.get(t)
    const link = links.get(t)
    rows.push({
      time: t, CPU: h?.avg_cpu ?? null, Memory: h?.avg_mem_pct ?? null,
      RX: link?.avg_rx_bps == null ? null : link.avg_rx_bps / 1e6,
      TX: link?.avg_tx_bps == null ? null : link.avg_tx_bps / 1e6,
    })
  }
  return rows
}
