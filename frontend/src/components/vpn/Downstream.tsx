import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type VpnPeerResponse } from '@/lib/api'
import { Button } from '@/components/ui/button'

type Host = { name: string; address: string }
type Target = Host & {
  id: string
  alias: string
  device_id: string | null
  apply: string[]
  remove: string[]
}
type Source = {
  devices: { id: number; name: string; ip: string }[]
  maps: { name: string; nodes: { ref: number; submap: boolean }[] }[]
}
type Result = {
  sys_name?: string
  sys_object_id?: string
  error?: string
  ping?: boolean
  device_id?: string
}

export function Downstream({ tenant, peers }: { tenant: string; peers: VpnPeerResponse[] }) {
  const [peer, setPeer] = useState('')
  return (
    <details className="border border-border rounded-lg p-4 bg-panel text-sm">
      <summary className="cursor-pointer font-semibold">Downstream monitoring</summary>
      <p className="my-3 text-text-secondary">
        Choose a gateway to monitor private devices over WireGuard. Each target uses one VPN
        address. The gateway’s site and alert dependency are applied on enrollment.
      </p>
      <select
        className="bg-panel border border-border rounded p-2"
        aria-label="Monitoring gateway"
        value={peer}
        onChange={(e) => setPeer(e.target.value)}
      >
        <option value="">Choose a gateway</option>
        {peers.map((p) => (
          <option key={p.id} value={p.id} disabled={!p.is_enabled}>
            {p.device_hostname} · {p.assigned_ip}
          </option>
        ))}
      </select>
      {peers.some((p) => p.id === peer) && <Targets key={peer} tenant={tenant} peer={peer} />}
    </details>
  )
}

function Targets({ tenant, peer }: { tenant: string; peer: string }) {
  const url = '/api/tenants/' + tenant + '/vpn/peers/' + peer + '/targets'
  const targets = useQuery({
    queryKey: ['vpn-targets', tenant, peer],
    queryFn: async () => (await api.get<Target[]>(url)).data,
  })
  const source = useQuery({
    queryKey: ['dude', tenant],
    queryFn: async () => (await api.get<Source | null>('/api/tenants/' + tenant + '/dude')).data,
  })
  const [host, setHost] = useState<Host>({ name: '', address: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function reserve() {
    setError('')
    setBusy(true)
    try {
      await api.post(url, host)
      await targets.refetch()
      setHost({ name: '', address: '' })
    } catch {
      setError(
        'Could not reserve this address. Check the private IPv4 address, VPN capacity and gateway status.',
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="space-y-3 mt-4">
      {source.data && (
        <select
          value=""
          aria-label="Choose imported device"
          className="bg-panel p-2 border border-border rounded"
          onChange={(e) => {
            const d = source.data?.devices.find((d) => String(d.id) === e.target.value)
            if (d) setHost({ name: d.name, address: d.ip })
          }}
        >
          <option value="">Use a saved Dude device…</option>
          {source.data.devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name} · {d.ip} ·{' '}
              {source.data?.maps
                .filter((m) => m.nodes.some((n) => !n.submap && n.ref === d.id))
                .map((m) => m.name)
                .join(', ')}
            </option>
          ))}
        </select>
      )}
      <div className="flex flex-wrap gap-2">
        <input
          className="bg-panel border border-border rounded px-2"
          placeholder="Device name"
          aria-label="Device name"
          value={host.name}
          onChange={(e) => setHost({ ...host, name: e.target.value })}
        />
        <input
          className="bg-panel border border-border rounded px-2"
          placeholder="Private IPv4 address"
          aria-label="Private IPv4 address"
          value={host.address}
          onChange={(e) => setHost({ ...host, address: e.target.value })}
        />
        <Button
          type="button"
          disabled={busy || !host.name.trim() || !host.address}
          onClick={reserve}
        >
          Reserve address
        </Button>
      </div>
      <p className="text-text-muted">
        Reservation updates the tunnel. Review and apply the generated commands on the gateway
        before testing. Use a unique device name in this organization.
      </p>
      {targets.isError && <p>Unable to load targets.</p>}
      {error && <p role="alert">{error}</p>}
      {targets.data?.map((t) => (
        <Monitor key={t.id} target={t} url={url + '/' + t.id} refresh={() => targets.refetch()} />
      ))}
    </div>
  )
}

function Monitor({
  target: t,
  url,
  refresh,
}: {
  target: Target
  url: string
  refresh: () => void
}) {
  const [community, setCommunity] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [verified, setVerified] = useState(false)
  async function act(action: 'probe' | 'enroll' | 'remove') {
    setBusy(true)
    setVerified(false)
    setMessage('')
    try {
      if (action === 'remove') {
        await api.delete(url)
        refresh()
        return
      }
      const { data } = await api.post<Result>(url + '/probe', {
        community,
        enroll: action === 'enroll',
      })
      const ping = data.ping == null ? 'Unavailable' : data.ping ? 'Reply' : 'No reply'
      setMessage(
        [
          'Ping · ' + ping,
          data.error || data.sys_name,
          data.sys_object_id,
          data.device_id ? 'Enrolled' : '',
        ]
          .filter(Boolean)
          .join(' · '),
      )
      if (action === 'enroll') {
        refresh()
        setCommunity('')
      } else setVerified(!!data.sys_object_id)
    } catch {
      setMessage('Request failed. Check the peer, device name, permissions and SNMP settings.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <details className="border-t border-border pt-3">
      <summary className="cursor-pointer">
        {t.name} · {t.address} → {t.alias} · {t.device_id ? 'Enrolled' : 'Reserved'}
      </summary>
      <p className="my-2">
        RouterOS 7 · Verify the wg-portal interface and firewall order. These commands replace only
        rules with this target’s comment.
      </p>
      <pre className="p-3 bg-elevated overflow-x-auto text-xs">{t.apply.join('\n')}</pre>
      <div className="my-3 flex gap-2 flex-wrap">
        <input
          disabled={busy}
          aria-label="Read-only SNMP v2c community"
          placeholder="Read-only v2c community"
          className="bg-panel border border-border rounded px-2"
          autoComplete="off"
          type="password"
          value={community}
          onChange={(e) => {
            setCommunity(e.target.value)
            setVerified(false)
          }}
        />
        <Button type="button" disabled={busy || !community} onClick={() => act('probe')}>
          Test ping and SNMP
        </Button>
        {!t.device_id && (
          <Button type="button" disabled={busy || !verified} onClick={() => act('enroll')}>
            Enroll and start polling
          </Button>
        )}
      </div>
      <p role="status">{message}</p>
      <details className="mt-3">
        <summary>Remove mapping</summary>
        <p>
          Remove the enrolled device from inventory first. Run these commands on the gateway before
          releasing the address.
        </p>
        <pre className="p-3 bg-elevated overflow-x-auto text-xs">{t.remove.join('\n')}</pre>
        <Button type="button" disabled={busy || !!t.device_id} onClick={() => act('remove')}>
          Release address
        </Button>
      </details>
    </details>
  )
}
