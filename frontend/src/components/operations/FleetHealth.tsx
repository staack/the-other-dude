import { Capacity } from './Capacity'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { RadioTower, RefreshCw } from 'lucide-react'
import { toast } from 'sonner'
import { api, configHistoryApi } from '@/lib/api'
import { useAuth, isSuperAdmin, isTenantAdmin } from '@/lib/auth'
import { useUIStore } from '@/lib/store'
import { Card } from '@/components/ui/card'
import { Dialog, DialogContent, DialogTitle, DialogDescription } from '@/components/ui/dialog'

interface Device {
  id: string
  hostname: string
  status: string
  device_type: string
  upstream_id: string | null
  last_seen: string | null
  sample_at: string | null
  coverage: string
  backup: string
  backup_at: string | null
  backup_failed_at: string | null
  verified_at: string | null
  encryption_tier: number | null
  enabled: boolean
  cron: string
  drift: string
  snapshot_id: string | null
  snapshot_at: string | null
  config_approved_at: string | null
  offline_at: string | null
  active: number | null
  site_id: string | null
}
type Fleet = { devices: Device[]; incidents: { root: string; members: string[] }[]; as_of: string }
type History = { device_id: string; at: string; activity: string }
type Detail =
  | { kind: 'timeline'; members: string[] }
  | { kind: 'dependency' | 'baseline'; device: Device }
const tabs = [
  'Incidents',
  'Monitoring coverage',
  'Backup health',
  'Configuration drift',
  'Dependencies',
] as const
const button =
  'rounded-sm border border-border-default bg-panel px-3 py-2 text-xs font-medium hover:bg-elevated disabled:opacity-50'
const action = 'text-accent text-xs font-medium hover:underline disabled:opacity-50'
const when = (s: string | null) => (s ? new Date(s).toLocaleString() : '—')
function state(text: string) {
  const ok = ['Matches', 'Current'].includes(text)
  return (
    <span
      className={
        ok
          ? 'text-success'
          : text === 'Verification failed' || text === 'Failed' || text === 'Changed'
            ? 'text-error'
            : 'text-warning'
      }
    >
      {text}
    </span>
  )
}
export function FleetHealth() {
  const { user } = useAuth()
  const selected = useUIStore((s) => s.selectedTenantId)
  const tenant = isSuperAdmin(user) ? selected : user?.tenant_id
  if (!isTenantAdmin(user)) return <p role="alert">Fleet Health requires administrator access.</p>
  if (!tenant) return <p>Select an organization to open Fleet Health.</p>
  return <Workspace key={tenant} tenant={tenant} />
}

function Workspace({ tenant }: { tenant: string }) {
  const base = '/api/tenants/' + tenant + '/operations'
  const [tab, setTab] = useState<(typeof tabs)[number]>('Incidents')
  const [filter, setFilter] = useState('')
  const [limit, setLimit] = useState(5)
  const [detail, setDetail] = useState<Detail | null>(null)
  const [attention, setAttention] = useState(false)
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['operations', tenant, limit],
    queryFn: ({ signal }) =>
      api.get<Fleet>(base, { params: { minutes: limit }, signal }).then((r) => r.data),
    refetchInterval: 60000,
    retry: false,
  })
  const save = useMutation({
    mutationFn: ({ url, body }: { url: string; body?: object }) =>
      body ? api.put(base + url, body) : api.post(base + url),
    onSuccess: (_, v) => {
      toast.success(
        v.body
          ? 'Dependency saved'
          : v.url.includes('/verify')
            ? 'Both backup files opened successfully'
            : 'Baseline approved',
      )
      setDetail(null)
      void queryClient.invalidateQueries({ queryKey: ['operations', tenant] })
    },
    onError: (_, v) => {
      toast.error(
        v.url.endsWith('/verify')
          ? 'Verification failed. Check OpenBao and backup storage.'
          : 'Action failed. Refresh and check your selection.',
      )
      void queryClient.invalidateQueries({ queryKey: ['operations', tenant] })
    },
  })
  const fleet = query.data
  const devices = fleet?.devices ?? []
  const byId = new Map(devices.map((d) => [d.id, d]))
  const routers = devices.filter((d) => d.device_type === 'routeros')
  const blind = devices.filter((d) => d.coverage !== 'Current')
  const issues = (d: Device) => d.backup !== 'Current' || d.encryption_tier !== 2
  const matches = (d: Device) => d.hostname.toLowerCase().includes(filter.trim().toLowerCase())
  const backup = tab === 'Backup health'
  const drift = tab === 'Configuration drift'
  const coverage = tab === 'Monitoring coverage'
  const rows = (backup || drift ? routers : devices).filter(
    (d) =>
      matches(d) &&
      (!attention ||
        (backup
          ? issues(d)
          : drift
            ? d.drift !== 'Matches'
            : coverage
              ? d.coverage !== 'Current'
              : !d.upstream_id)),
  )
  const incidents = (fleet?.incidents ?? []).filter((i) =>
    i.members.some((id) => matches(byId.get(id)!)),
  )
  const name = (d: Device) => (
    <Link
      className="font-medium text-accent hover:underline"
      to="/tenants/$tenantId/devices/$deviceId"
      params={{ tenantId: tenant, deviceId: d.id }}
    >
      {d.hostname}
    </Link>
  )
  const timeline = (members: string[]) => (
    <button className={action} onClick={() => setDetail({ kind: 'timeline', members })}>
      Timeline
    </button>
  )
  const summary = [
    ['Offline incidents', fleet?.incidents.length],
    ['Monitoring gaps', blind.length],
    ['Backups to review', routers.filter(issues).length],
    ['Changed configurations', routers.filter((d) => d.drift === 'Changed').length],
  ] as const
  function switchTab(t: (typeof tabs)[number]) {
    save.reset()
    setTab(t)
    setAttention(false)
    setFilter('')
  }
  return (
    <section className="mx-auto max-w-7xl space-y-4">
      <header className="flex items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 font-semibold text-lg">
            <RadioTower className="text-accent" size={19} /> Fleet Health
          </h1>
          <div className="text-xs text-text-muted">
            {fleet
              ? devices.length + ' devices · Updated ' + when(fleet.as_of)
              : 'Organization monitoring'}
          </div>
        </div>
        <button
          className={button + ' flex items-center gap-2'}
          disabled={query.isFetching}
          onClick={() => void query.refetch()}
        >
          <RefreshCw size={15} /> Refresh
        </button>
      </header>
      {query.isError ? (
        <p role="alert">Fleet Health unavailable. Check connectivity and retry.</p>
      ) : !fleet ? (
        <p role="status">Loading devices…</p>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            {summary.map(([title, count], i) => (
              <button
                key={title}
                className="rounded-sm border border-border-default bg-panel p-4 text-left hover:border-accent"
                onClick={() => switchTab(tabs[i])}
              >
                <span className="text-xs text-text-secondary">{title}</span>
                <strong
                  className={'block mt-1 text-2xl tabular-nums ' + (count ? 'text-warning' : '')}
                >
                  {count}
                </strong>
              </button>
            ))}
          </div>
          <Capacity asOf={fleet.as_of} tenant={tenant} devices={devices} />
          <nav
            aria-label="Fleet Health views"
            className="flex flex-wrap gap-4 border-b border-border-default"
          >
            {tabs.map((t) => (
              <button
                key={t}
                className={
                  'text-sm font-medium pb-2 border-b-2 ' +
                  (t === tab ? 'text-accent border-accent' : 'text-text-muted border-transparent')
                }
                aria-pressed={tab === t}
                onClick={() => switchTab(t)}
              >
                {t}
              </button>
            ))}
          </nav>
          <div className="flex flex-wrap items-center gap-4 text-xs">
            <input
              className={button}
              placeholder="Find a device"
              aria-label="Find a device"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            {coverage && (
              <label>
                Stale after{' '}
                <select
                  className={button}
                  value={limit}
                  onChange={(e) => setLimit(Number(e.target.value))}
                >
                  {[2, 5, 10, 15, 30, 60, 360, 1440].map((m) => (
                    <option key={m} value={m}>
                      {m} min
                    </option>
                  ))}
                </select>
              </label>
            )}
            {tab !== 'Incidents' && (
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={attention}
                  onChange={(e) => setAttention(e.target.checked)}
                />
                {tab === 'Dependencies' ? 'Unassigned only' : 'Needs review'}
              </label>
            )}
          </div>
          {tab === 'Incidents' ? (
            <>
              <p className="text-xs text-text-muted">
                Live offline alerts grouped by confirmed upstream paths within five minutes. Review{' '}
                <Link className={action} to="/alerts">
                  all alerts
                </Link>{' '}
                for other failures.
              </p>
              {!incidents.length && (
                <Card className="p-5 text-sm">
                  {filter ? 'No matching incidents.' : 'No active offline incidents.'}
                </Card>
              )}
              {incidents.map((i) => {
                const root = byId.get(i.root)!
                const sites = new Set(i.members.map((id) => byId.get(id)?.site_id).filter(Boolean))
                return (
                  <Card key={i.root} className="space-y-3 p-4 text-sm">
                    <div className="flex flex-wrap justify-between gap-3">
                      <h2>
                        {name(root)} ·{' '}
                        <span className="text-error">
                          {i.members.length > 1 ? 'Probable upstream outage' : 'Offline'}
                        </span>
                      </h2>
                      {timeline(i.members)}
                    </div>
                    <div className="text-xs text-text-secondary">
                      {i.members.length} affected · {sites.size} known sites · Since{' '}
                      {when(root.offline_at)} · Last backup {when(root.backup_at)}
                    </div>
                    {i.members.length > 1 && (
                      <details>
                        <summary className="cursor-pointer text-xs">Affected devices</summary>
                        <div className="mt-3 flex flex-wrap gap-4">
                          {i.members.map((id) => (
                            <span key={id}>{name(byId.get(id)!)}</span>
                          ))}
                        </div>
                      </details>
                    )}
                  </Card>
                )
              })}
            </>
          ) : (
            <>
              <p className="text-xs text-text-muted">
                {backup
                  ? 'RouterOS only. Times are local. Schedules use UTC. Verification reads both encrypted files without applying them.'
                  : drift
                    ? 'Compare the latest collected RouterOS snapshot with the approved baseline. Approval never changes the router.'
                    : coverage
                      ? 'Latest health, interface or SNMP sample in the past 24 hours. Choose a threshold longer than the polling interval.'
                      : 'Only assign confirmed upstream paths. Removing a relationship stops grouping future incidents.'}
              </p>
              <Card className="overflow-x-auto">
                <table className="w-full text-xs text-left">
                  <thead className="text-text-muted bg-elevated">
                    <tr>
                      {[
                        'Device',
                        ...(backup
                          ? ['Backup', 'Last success', 'Schedule', 'Protection']
                          : drift
                            ? ['Baseline status', 'Latest snapshot', 'Approved']
                            : coverage
                              ? ['Coverage', 'Last contact', 'Last sample']
                              : ['Upstream', 'Assignment']),
                        'Activity',
                      ].map((h) => (
                        <th key={h} className="px-4 py-3 font-medium">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((d) => (
                      <tr
                        key={d.id}
                        className="border-t border-border-subtle [&>td]:px-4 [&>td]:py-3"
                      >
                        <td>
                          {name(d)}
                          <div className="text-text-muted">
                            {d.status} · {d.active ?? 0} firing
                          </div>
                        </td>
                        {backup ? (
                          <>
                            <td>
                              {state(d.backup)}
                              {d.backup === 'Failed' && <div>{when(d.backup_failed_at)}</div>}
                            </td>
                            <td>{when(d.backup_at)}</td>
                            <td className="whitespace-nowrap font-mono">
                              {d.enabled ? d.cron : 'Disabled'}
                            </td>
                            <td>
                              {d.encryption_tier === 2 ? (
                                <>
                                  {d.verified_at
                                    ? 'Verified ' + when(d.verified_at)
                                    : 'Transit · unverified'}
                                  <div>
                                    <button
                                      disabled={save.isPending}
                                      className={action}
                                      onClick={() => save.mutate({ url: '/' + d.id + '/verify' })}
                                    >
                                      Verify files
                                    </button>
                                  </div>
                                </>
                              ) : d.backup_at ? (
                                'Legacy · review'
                              ) : (
                                '—'
                              )}
                            </td>
                          </>
                        ) : drift ? (
                          <>
                            <td>{state(d.drift)}</td>
                            <td>
                              {when(d.snapshot_at)}
                              {d.snapshot_id && (
                                <div>
                                  <button
                                    className={action}
                                    onClick={() => setDetail({ kind: 'baseline', device: d })}
                                  >
                                    Review snapshot
                                  </button>
                                </div>
                              )}
                            </td>
                            <td>{when(d.config_approved_at)}</td>
                          </>
                        ) : coverage ? (
                          <>
                            <td>{state(d.coverage)}</td>
                            <td>{when(d.last_seen)}</td>
                            <td>{when(d.sample_at)}</td>
                          </>
                        ) : (
                          <>
                            <td>
                              {d.upstream_id ? byId.get(d.upstream_id)?.hostname : 'Unassigned'}
                            </td>
                            <td>
                              <button
                                className={action}
                                onClick={() => setDetail({ kind: 'dependency', device: d })}
                              >
                                Edit upstream
                              </button>
                            </td>
                          </>
                        )}
                        <td>{timeline([d.id])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!rows.length && (
                  <p className="p-5 text-sm text-text-muted">No matching devices.</p>
                )}
              </Card>
            </>
          )}
        </>
      )}
      {detail && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !save.isPending) {
              save.reset()
              setDetail(null)
            }
          }}
        >
          <DialogContent className="max-w-3xl max-h-[85vh] overflow-auto">
            <DialogTitle>
              {detail.kind === 'timeline' ? 'Incident timeline' : detail.device.hostname}
            </DialogTitle>
            <DialogDescription>
              {detail.kind === 'timeline'
                ? 'Latest 200 events over 30 days, newest first.'
                : detail.kind === 'baseline'
                  ? 'Review this snapshot before setting a new baseline. This replaces any previous approval.'
                  : 'Choose the upstream device this device depends on.'}
            </DialogDescription>
            {detail.kind === 'timeline' ? (
              <Timeline tenant={tenant} members={detail.members} devices={byId} />
            ) : detail.kind === 'baseline' ? (
              <Review
                tenant={tenant}
                device={detail.device}
                busy={save.isPending}
                approve={() =>
                  save.mutate({
                    url: '/' + detail.device.id + '/baseline/' + detail.device.snapshot_id,
                  })
                }
              />
            ) : (
              <form
                className="flex flex-wrap gap-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  save.mutate({
                    url: '/' + detail.device.id + '/dependency',
                    body: { upstream_id: new FormData(e.currentTarget).get('upstream') || null },
                  })
                }}
              >
                <select
                  aria-label="Upstream device"
                  name="upstream"
                  className={button + ' max-w-full'}
                  defaultValue={detail.device.upstream_id ?? ''}
                >
                  <option value="">Unassigned</option>
                  {devices
                    .filter((d) => d.id !== detail.device.id)
                    .map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.hostname}
                      </option>
                    ))}
                </select>
                <button className={button} disabled={save.isPending}>
                  Save dependency
                </button>
              </form>
            )}
            {save.isError && (
              <p role="alert" className="text-error text-sm">
                Could not save. Check for dependency loops or a newer snapshot.
              </p>
            )}
          </DialogContent>
        </Dialog>
      )}
    </section>
  )
}

function Timeline({
  tenant,
  members,
  devices,
}: {
  tenant: string
  members: string[]
  devices: Map<string, Device>
}) {
  const q = useQuery({
    queryKey: ['operations', tenant, 'history', members],
    queryFn: ({ signal }) =>
      api
        .post<
          History[]
        >('/api/tenants/' + tenant + '/operations/timeline', { devices: members }, { signal })
        .then((r) => r.data),
    gcTime: 0,
    retry: false,
  })
  if (q.isError) return <p role="alert">Timeline unavailable.</p>
  if (!q.data) return <p>Loading…</p>
  if (!q.data.length) return <p>No recorded activity.</p>
  return (
    <ol>
      {q.data.map((e, i) => (
        <li
          key={i}
          className="grid gap-1 border-t border-border-subtle py-3 text-sm sm:grid-cols-3"
        >
          <span className="text-text-muted">{when(e.at)}</span>
          <strong>{devices.get(e.device_id)?.hostname}</strong>
          <span>{e.activity}</span>
        </li>
      ))}
    </ol>
  )
}

function Review({
  tenant,
  device,
  busy,
  approve,
}: {
  tenant: string
  device: Device
  busy: boolean
  approve: () => void
}) {
  const q = useQuery({
    queryKey: ['snapshot-review', tenant, device.id, device.snapshot_id],
    queryFn: () => configHistoryApi.getSnapshot(tenant, device.id, device.snapshot_id!),
    gcTime: 0,
    retry: false,
  })
  if (q.isError) return <p role="alert">Snapshot unavailable. Refresh and try again.</p>
  if (!q.data) return <p>Opening snapshot…</p>
  return (
    <>
      <pre className="max-h-80 overflow-auto bg-elevated p-3 text-xs">{q.data.config_text}</pre>
      <button className={button} onClick={approve} disabled={busy}>
        Approve as baseline
      </button>
    </>
  )
}
