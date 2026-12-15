import { useEffect, useMemo, useState } from 'react'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, ChevronLeft, ChevronRight } from 'lucide-react'
import { metricsApi, type FleetDevice } from '@/lib/api'
import { useAuth, isSuperAdmin } from '@/lib/auth'
import { useUIStore } from '@/lib/store'
import { TopologyMap } from '@/components/network/TopologyMap'
import { ShiftLog } from '@/components/operations/ShiftLog'
import { Scope } from '@/components/operations/Scope'
import { contact, percent, tenantDevices } from '@/components/operations/data'

type View = 'map' | 'log' | 'scope'
export const Route = createFileRoute('/_authenticated/operations')({
  validateSearch: (search): { view: View; device?: string } => ({
    view: search.view === 'log' || search.view === 'scope' ? search.view : 'map',
    device: typeof search.device === 'string' ? search.device : undefined,
  }),
  component: Operations,
})

function Operations() {
  const user = useAuth((s) => s.user)
  const selected = useUIStore((s) => s.selectedTenantId)
  const tenant = isSuperAdmin(user) ? selected : user?.tenant_id
  if (!tenant || !user) return <p>Select an organization in the navigation menu to open operations.</p>
  return <Workspace key={user.id + tenant} user={user.id} tenant={tenant} />
}

function Workspace({ user, tenant }: { user: string; tenant: string }) {
  const { view, device } = Route.useSearch()
  const navigate = Route.useNavigate()
  const [review, setReview] = useState(false)
  const fleet = useQuery({
    queryKey: ['operations', user, tenant, 'fleet'],
    queryFn: () => metricsApi.fleetSummary(tenant),
    refetchInterval: 30_000,
  })
  const devices = useMemo(() => tenantDevices(fleet.data ?? [], tenant), [fleet.data, tenant])
  const statuses = useMemo(() => new Map(devices.map((d) => [d.id, d.status])), [devices])
  const current = devices.find((d) => d.id === device) ?? devices[0]
  useEffect(() => {
    if (current && current.id !== device) {
      void navigate({ search: { view, device: current.id }, replace: true })
    }
  }, [current, device, navigate, view])
  if (fleet.isPending) return <p role="status">Loading devices…</p>
  if (fleet.isError) return <p role="alert">Fleet unavailable. <button className="underline" onClick={() => void fleet.refetch()}>Retry</button></p>
  if (!devices.length) return <p>No devices in this organization.</p>
  const index = devices.indexOf(current)
  const select = (id: string) => {
    if (devices.some((d) => d.id === id)) void navigate({ search: { view, device: id }, replace: true })
  }
  const step = (n: number) => select(devices[(index + devices.length + n) % devices.length].id)
  const needsReview = devices.filter((d) => d.status !== 'online')

  return (
    <div className="mx-auto max-w-[1600px] space-y-4">
      <div className="flex items-center gap-2 flex-wrap">
        <strong>{current.tenant_name}</strong><ChevronRight size={14} />
        <select className="border rounded-md bg-panel py-1.5 px-2 max-w-full" aria-label="Device"
          value={current.id} onChange={(e) => select(e.target.value)}>
          {devices.map((d) => <option key={d.id} value={d.id}>{d.hostname} · {d.ip_address}</option>)}
        </select>
        <span className="ml-auto text-xs text-text-muted font-mono">Fleet updated {contact(new Date(fleet.dataUpdatedAt).toISOString())}</span>
      </div>
      {view === 'map' ? (
        <>
          <section className="grid xl:grid-cols-[1fr_320px] rounded-lg border overflow-hidden bg-panel">
            <div className="relative min-w-0 h-[clamp(475px,56vh,780px)]">
              <TopologyMap tenantId={tenant} fleet={statuses} selectedId={current.id} onSelect={select} />
              <h1 className="absolute pointer-events-none left-4 top-3 text-xl">Network lines</h1>
            </div>
            <aside className="border-t xl:border-t-0 xl:border-l p-5 flex flex-col gap-4 min-w-0">
              <div className="flex items-center">
                <span className="font-mono text-xs text-text-muted uppercase tracking-wider mr-auto">Device {index + 1} / {devices.length}</span>
                <button className="p-2 border rounded-l-md" aria-label="Previous device" onClick={() => step(-1)}><ChevronLeft size={16} /></button>
                <button className="p-2 border border-l-0 rounded-r-md" aria-label="Next device" onClick={() => step(1)}><ChevronRight size={16} /></button>
              </div>
              <div>
                <h2 className="text-3xl break-words mb-2">{current.hostname}</h2>
                <Status device={current} /> <span className="ml-2 text-text-muted">{current.model}</span>
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-3 py-4 border-y text-text-secondary">
                <dt>Address</dt><dd className="text-right break-all font-mono">{current.ip_address}</dd>
                <dt>Last contact</dt><dd className="text-right font-mono text-xs">{contact(current.last_seen)}</dd>
                <dt>Last CPU</dt><dd className="text-right font-mono">{percent(current.last_cpu_load)}</dd>
                <dt>Last memory</dt><dd className="text-right font-mono">{percent(current.last_memory_used_pct)}</dd>
              </dl>
              <Link className="text-accent font-medium hover:underline" to="/tenants/$tenantId/devices/$deviceId"
                params={{ tenantId: tenant, deviceId: current.id }}>Open device details</Link>
              <div className="flex gap-2 mt-auto">
                <Link to="/operations" search={{ view: 'scope', device: current.id }}
                  className="flex flex-1 items-center justify-between rounded-md bg-accent text-primary-foreground px-3 py-2 font-medium">Inspect signal <ArrowRight size={16} /></Link>
                <Link to="/operations" search={{ view: 'log', device: current.id }} className="border rounded-md px-3 py-2">View log</Link>
              </div>
            </aside>
          </section>
          <div className="flex items-center gap-1">
            <h2 className="text-xl mr-auto">Devices</h2>
            <button className="rounded-md px-2 py-1 aria-pressed:bg-panel" aria-pressed={review} onClick={() => setReview(true)}>Needs review · {needsReview.length}</button>
            <button className="rounded-md px-2 py-1 aria-pressed:bg-panel" aria-pressed={!review} onClick={() => setReview(false)}>All · {devices.length}</button>
          </div>
          <div className="overflow-auto border-y">
            <table className="w-full text-left whitespace-nowrap [&_td]:p-3 [&_th]:p-3">
              <thead className="text-xs text-text-muted uppercase font-mono"><tr>
                <th>Device</th><th>State</th><th>Address</th><th>Model</th><th>Last contact</th><th>Last CPU</th>
              </tr></thead>
              <tbody>{(review ? needsReview : devices).map((d) => (
                <tr className={d === current ? 'border-t bg-accent-soft' : 'border-t bg-panel'} key={d.id}>
                  <td><button className="font-semibold hover:underline" aria-pressed={d === current}
                    onClick={() => { select(d.id); document.getElementById('main-content')?.scrollTo(0, 0) }}>{d.hostname}</button></td>
                  <td><Status device={d} /></td><td className="font-mono text-xs">{d.ip_address}</td>
                  <td>{d.model ?? '—'}</td><td>{contact(d.last_seen)}</td><td>{percent(d.last_cpu_load)}</td>
                </tr>
              ))}</tbody>
            </table>
            {review && !needsReview.length && <p className="p-4">All devices report online.</p>}
          </div>
        </>
      ) : view === 'log'
        ? <ShiftLog key={current.id} device={current} user={user} />
        : <Scope key={current.id} device={current} user={user} />}
    </div>
  )
}

function Status({ device }: { device: FleetDevice }) {
  const color = device.status === 'online' ? 'text-success' : device.status === 'offline' ? 'text-error' : 'text-unknown'
  return <span className={'capitalize font-semibold ' + color}>{device.status}</span>
}
