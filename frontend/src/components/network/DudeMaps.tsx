import { alertsApi } from '@/lib/alertsApi'
import { useAuth, isTenantAdmin } from '@/lib/auth'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, metricsApi, type FleetDevice } from '@/lib/api'

type Named = { id: number; name: string }
type Item = { id: number; ref: number; submap: boolean; x: number; y: number }
type Layout = Named & {
  interval: number
  timeout: number
  attempts: number
  notifications: number[]
  nodes: Item[]
  links: {
    id: number
    source: number
    target: number
    interface: number | null
  }[]
}
type Probe = Named & {
  kind: string
  metric: string | null
  port: number
  oid: string
  dialogue: boolean
}
type Document = {
  tenant: string
  devices: (Named & { ip: string })[]
  maps: Layout[]
  services: {
    id: number
    device: number
    probe: number
    enabled: boolean
    notifications: number[]
  }[]
  probes: Probe[]
  notifications: (Named & {
    kind: string
    port: number
    enabled: boolean
    transitions: number[]
  })[]
}

const transition = new Map([
  [65538, 'Up → down'],
  [262146, 'Unstable → down'],
  [131073, 'Down → up'],
])

function reading(p: Probe, device?: FleetDevice) {
  if (!device) return 'Unmatched'
  if (p.metric === 'cpu' && device.last_cpu_load != null) return device.last_cpu_load + '% CPU'
  if (p.metric === 'memory' && device.last_memory_used_pct != null)
    return device.last_memory_used_pct + '% memory'
  if (p.oid === '1.3.6.1.2.1.1.3.0' && device.uptime_seconds != null)
    return device.uptime_seconds + 's device uptime'
  if (p.kind === 'ping') return 'TOD status · ' + device.status
  return 'Review required'
}

const metrics = new Map([
  ['cpu', 'cpu_load'],
  ['memory', 'memory_used_pct'],
  ['disk', 'disk_used_pct'],
])

export function RuleDraft({
  tenant,
  device,
  metric,
  service,
  attempts,
  source,
}: {
  tenant: string
  device: FleetDevice
  metric: string
  service: number
  attempts: number
  source: string
}) {
  const channels = useQuery({
    queryKey: ['dude-channels', tenant],
    queryFn: () => alertsApi.getNotificationChannels(tenant),
  })
  const [channel, setChannel] = useState('')
  const [threshold, setThreshold] = useState('')
  const [state, setState] = useState('')
  async function create() {
    if (
      !device.id ||
      !threshold ||
      !Number.isFinite(Number(threshold)) ||
      Number(threshold) < 0 ||
      Number(threshold) > 100
    )
      return
    setState('Checking…')
    const name = ['Dude', service, device.hostname, metric].join(' · ')
    try {
      const rules = await alertsApi.getAlertRules(tenant)
      if (rules.some((r) => r.device_id === device.id && r.name === name)) {
        setState('Already in Alerts')
        return
      }
      await alertsApi.createAlertRule(tenant, {
        name,
        device_id: device.id,
        metric,
        operator: 'gt',
        threshold: Number(threshold),
        duration_polls: attempts,
        severity: 'warning',
        enabled: false,
        channel_ids: channel ? [channel] : [],
      })
      setState('Disabled rule saved in Alerts')
    } catch {
      setState('Check Alerts before retrying')
    }
  }
  return (
    <div className="space-y-2 py-2">
      <p>
        New warning for {device.hostname} · {metric} above the chosen % for {attempts} TOD polls.
        This replaces the source condition. Source notifications · {source || 'none'}
      </p>
      <input
        className="bg-panel border border-border p-1 w-24"
        aria-label="Threshold percent"
        type="number"
        min="0"
        max="100"
        placeholder="%"
        value={threshold}
        onChange={(e) => setThreshold(e.target.value)}
      />
      <select
        className="bg-panel block w-full"
        aria-label="Destination channel"
        value={channel}
        onChange={(e) => setChannel(e.target.value)}
      >
        <option value="">No delivery</option>
        {channels.data?.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name} ({c.channel_type})
          </option>
        ))}
      </select>
      <button
        type="button"
        className="text-accent"
        disabled={!!state || !threshold}
        onClick={create}
      >
        Create disabled rule
      </button>
      <p role="status">{state}</p>
    </div>
  )
}

type Binding = { address: string; alias: string; device_id: string }

export function ImportedLayout({
  bindings = [],
  canCreate = false,
  doc,
  fleet,
}: {
  bindings?: Binding[]
  canCreate?: boolean
  doc: Document
  fleet: FleetDevice[]
}) {
  const [editing, setEditing] = useState<number>()
  const [active, setActive] = useState<number>()
  const layout = doc.maps.find((m) => m.id === active) ?? doc.maps[0]
  const nodes = new Map(layout.nodes.map((n) => [n.id, n]))
  const devices = new Map(doc.devices.map((d) => [d.id, d]))
  const inventory = new Map(
    fleet.filter((d) => d.tenant_id === doc.tenant).map((d) => [d.ip_address.split('/')[0], d]),
  )
  const aliases = new Set(bindings.map((b) => b.alias))
  const linked = new Map(bindings.map((b) => [b.device_id, b.address]))
  const byName = new Map(
    fleet.filter((d) => d.tenant_id === doc.tenant && linked.has(d.id)).map((d) => [d.hostname, d]),
  )
  const matched = new Map(
    doc.devices.map((d) => {
      const via = byName.get(d.name)
      if (via && linked.get(via.id) === d.ip) return [d.id, via] as const
      const live = aliases.has(d.ip) ? undefined : inventory.get(d.ip)
      return [d.id, live?.hostname === d.name ? live : undefined]
    }),
  )
  const probes = new Map(doc.probes.map((p) => [p.id, p]))
  const channels = new Map(doc.notifications.map((c) => [c.id, c.name]))
  const routes = (ids: number[]) => ids.map((id) => channels.get(id)).join(', ')
  const axis = (key: 'x' | 'y') => {
    const values = layout.nodes.map((n) => n[key])
    const low = Math.min(...values),
      span = Math.max(...values) - low
    return (n: Item) => (span ? (n[key] - low) / span : 0.5)
  }
  const x = axis('x'),
    y = axis('y')
  const width = Math.min(8000, Math.max(720, Math.sqrt(nodes.size) * 300))
  const height = Math.min(6000, Math.max(320, Math.sqrt(nodes.size) * 135))
  const point = (n: Item) => ({
    x: 100 + x(n) * (width - 200),
    y: 45 + y(n) * (height - 90),
  })
  const counts = new Map<number, number>()
  for (const s of doc.services) counts.set(s.probe, (counts.get(s.probe) ?? 0) + 1)
  return (
    <div className="space-y-4">
      <p>
        {doc.devices.length} devices · {doc.maps.length} maps · {doc.services.length} services ·{' '}
        {doc.probes.length} probes · {doc.notifications.length} notifications
      </p>
      <div className="flex flex-wrap gap-4">
        {doc.maps.map((m) => (
          <button
            type="button"
            key={m.id}
            aria-pressed={m === layout}
            className="border-b-2 border-transparent aria-pressed:border-accent py-1"
            onClick={() => setActive(m.id)}
          >
            {m.name}
          </button>
        ))}
      </div>
      <p>
        {layout.interval}s interval · {layout.timeout}s timeout · {layout.attempts} attempts ·{' '}
        {layout.links.length} links · {routes(layout.notifications) || 'No map notifications'}
      </p>
      <div className="overflow-auto rounded-lg border border-border">
        <div className="relative mx-auto" style={{ width, height }}>
          <svg width={width} height={height} aria-hidden="true">
            {layout.links.map((l) => {
              const a = point(nodes.get(l.source)!),
                b = point(nodes.get(l.target)!)
              return (
                <g key={l.id}>
                  <line
                    x1={a.x}
                    y1={a.y}
                    x2={b.x}
                    y2={b.y}
                    stroke="currentColor"
                    opacity=".4"
                    strokeWidth="2"
                  />
                  {l.interface !== null && (
                    <text
                      fill="currentColor"
                      x={(a.x + b.x) / 2}
                      y={(a.y + b.y) / 2 - 5}
                      textAnchor="middle"
                    >
                      ifIndex {l.interface}
                    </text>
                  )}
                </g>
              )
            })}
          </svg>
          {layout.nodes.map((n) => {
            const pos = point(n)
            return (
              <div
                key={n.id}
                className="absolute text-center rounded-md border border-border bg-panel p-2 break-words w-40"
                style={{
                  left: pos.x,
                  top: pos.y,
                  transform: 'translate(-50%,-50%)',
                }}
              >
                {n.submap ? (
                  <button type="button" className="text-accent" onClick={() => setActive(n.ref)}>
                    ↗ {doc.maps.find((m) => m.id === n.ref)?.name}
                  </button>
                ) : (
                  <>
                    <strong>{devices.get(n.ref)?.name}</strong>
                    <div>
                      {devices.get(n.ref)?.ip} · {matched.get(n.ref)?.status ?? 'Unmatched'}
                    </div>
                  </>
                )}
              </div>
            )
          })}
        </div>
      </div>
      <p>
        Readings come from existing TOD devices with matching names and addresses. Status and uptime
        are approximate equivalents. Imported checks and delivery remain inactive.
      </p>
      <details>
        <summary>Service assignments ({doc.services.length})</summary>
        {doc.services.map((s) => (
          <div className="grid grid-cols-3 border-b border-border py-2" key={s.id}>
            <span>{devices.get(s.device)?.name}</span>
            <span>
              {probes.get(s.probe)?.name} {!s.enabled && '(disabled)'} {routes(s.notifications)}
            </span>
            <div>
              {reading(probes.get(s.probe)!, matched.get(s.device))}
              {canCreate &&
                s.enabled &&
                matched.get(s.device) &&
                metrics.has(probes.get(s.probe)?.metric ?? '') &&
                layout.nodes.some((n) => !n.submap && n.ref === s.device) &&
                layout.attempts > 0 &&
                layout.attempts <= 100 && (
                  <>
                    <button
                      className="block text-accent"
                      type="button"
                      onClick={() => setEditing(editing === s.id ? undefined : s.id)}
                    >
                      Adapt for Alerts
                    </button>
                    {editing === s.id && (
                      <RuleDraft
                        key={layout.id}
                        tenant={doc.tenant}
                        device={matched.get(s.device)!}
                        metric={metrics.get(probes.get(s.probe)!.metric!)!}
                        service={s.id}
                        attempts={layout.attempts}
                        source={routes(
                          s.notifications.length ? s.notifications : layout.notifications,
                        )}
                      />
                    )}
                  </>
                )}
            </div>
          </div>
        ))}
      </details>
      <details>
        <summary>Probe compatibility ({doc.probes.length})</summary>
        {doc.probes.map((p) => (
          <div key={p.id} className="grid grid-cols-3 border-b border-border py-2 break-words">
            <span>
              {p.name} · {counts.get(p.id) ?? 0} assigned
            </span>
            <span>
              {p.kind} {p.port || ''} {p.oid}
            </span>
            <span>
              {p.metric === 'cpu' || p.metric === 'memory'
                ? p.metric + ' reading'
                : p.metric === 'disk'
                  ? 'Disk expression recognized · adapt in Services'
                  : p.dialogue
                    ? 'Manual protocol dialogue'
                    : 'Review required'}
            </span>
          </div>
        ))}
      </details>
      <details>
        <summary>Notification definitions ({doc.notifications.length})</summary>
        {doc.notifications.map((c) => (
          <div key={c.id} className="border-b border-border py-2">
            {c.name} · {c.kind} {c.port || ''} ·{' '}
            {c.enabled ? 'enabled in source' : 'disabled in source'} ·{' '}
            {c.transitions.map((t) => transition.get(t) ?? 'Unknown transition').join(', ')}
          </div>
        ))}
      </details>
    </div>
  )
}

export function DudeMaps({ tenant }: { tenant: string }) {
  const { user } = useAuth()
  const admin = isTenantAdmin(user)
  const url = '/api/tenants/' + tenant + '/dude'
  const [draft, setDraft] = useState<Document>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const bindings = useQuery({
    queryKey: ['dude-bindings', tenant],
    queryFn: async () => (await api.get<Binding[]>(url + '/bindings')).data,
    refetchInterval: 30000,
  })
  const saved = useQuery({
    queryKey: ['dude', tenant],
    queryFn: async () => (await api.get<Document | null>(url)).data,
  })
  const fleet = useQuery({
    queryKey: ['dude-fleet', tenant],
    queryFn: () => metricsApi.fleetSummary(tenant),
    refetchInterval: 30000,
  })
  async function load(file: File) {
    setBusy(true)
    setDraft(undefined)
    setMessage('')
    try {
      if (file.size > 2097152) throw Error()
      const data = JSON.parse(await file.text())
      if (data?.format !== 'tod-dude-v2' || data.tenant !== tenant) throw Error()
      setDraft((await api.post<Document>(url + '/preview', data)).data)
    } catch {
      setMessage('Preview failed. Check the file, organization and administrator access.')
    } finally {
      setBusy(false)
    }
  }
  async function save() {
    setBusy(true)
    try {
      const result = await api.put<Document>(url, draft)
      saved.refetch()
      setMessage(
        'Saved ' + result.data.maps.length + ' maps with service and notification definitions.',
      )
      setDraft(undefined)
    } catch {
      setMessage('Save failed. Reload to check the stored import.')
    } finally {
      setBusy(false)
    }
  }
  const doc = draft ?? saved.data
  return (
    <section className="h-full overflow-auto p-5 text-sm space-y-4">
      <h2 className="font-semibold">The Dude · {tenant}</h2>
      <p>
        Convert the backup offline with scripts/dude_export.py. Administrators can save one layout
        per organization. Saving replaces the previous import. No devices are enrolled or contacted.
      </p>
      <input
        hidden={!admin}
        aria-label="Preview converted Dude JSON"
        type="file"
        accept=".json"
        disabled={busy}
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (file) void load(file)
        }}
      />
      {draft && (
        <>
          <button
            type="button"
            disabled={busy || !saved.isSuccess}
            className="text-accent mx-4"
            onClick={save}
          >
            {saved.data ? 'Replace saved import' : 'Save import'}
          </button>
          <button type="button" disabled={busy} onClick={() => setDraft(undefined)}>
            Discard preview
          </button>
        </>
      )}
      <p role="status">
        {message}{' '}
        {busy
          ? 'Working…'
          : saved.isError
            ? 'Cannot read saved import.'
            : draft
              ? 'Preview only'
              : ''}{' '}
        {fleet.isError ? 'Live inventory unavailable.' : ''}
      </p>
      {doc && (
        <ImportedLayout
          bindings={bindings.data}
          canCreate={admin && !draft && !busy}
          doc={doc}
          fleet={fleet.data ?? []}
        />
      )}
    </section>
  )
}
