import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Download, CheckCircle2, AlertTriangle } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { api } from '@/lib/api'
import { APP_VERSION } from '@/lib/version'

interface Report {
  checks: { name: string; detail: string; ok: boolean; latency_ms?: number }[]
  passed: boolean
  email_enabled: boolean
  checked_at: string
}

export function Readiness() {
  const [download, setDownload] = useState<'idle' | 'busy' | 'error'>('idle')
  const query = useQuery({
    queryKey: ['system-checks'],
    queryFn: ({ signal }) =>
      api.get<Report>('/api/system-health/checks', { timeout: 16000, signal }).then((r) => r.data),
    refetchInterval: 60000,
    retry: false,
    gcTime: 0,
  })
  async function diagnostics() {
    setDownload('busy')
    try {
      const res = await api.get<Blob>('/api/system-health/diagnostics', {
        responseType: 'blob',
        timeout: 16000,
      })
      if (res.data.type !== 'application/zip') throw Error()
      const a = document.createElement('a')
      a.href = URL.createObjectURL(res.data)
      a.download = 'tod-diagnostics.zip'
      a.click()
      setTimeout(() => URL.revokeObjectURL(a.href), 1000)
      setDownload('idle')
    } catch {
      setDownload('error')
    }
  }
  const data = query.data
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Upgrade readiness</h2>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <button
            className="text-accent"
            disabled={query.isFetching}
            onClick={() => void query.refetch()}
          >
            {query.isFetching ? 'Checking…' : 'Run checks'}
          </button>
          <button
            className="flex gap-2 items-center rounded-sm bg-accent px-3 py-2 text-primary-foreground"
            disabled={download === 'busy'}
            onClick={diagnostics}
          >
            <Download size={16} />
            {download === 'busy' ? 'Preparing…' : 'Diagnostic bundle'}
          </button>
        </div>
      </div>
      {download === 'error' && <p role="alert">Could not download diagnostics. Try again.</p>}
      {query.isError ? (
        <p role="alert">Checks unavailable. Verify API and database connectivity.</p>
      ) : (
        data && (
          <>
            <p className="text-sm text-text-secondary">
              {data.passed ? 'Automated checks passed' : 'Review flagged checks before upgrading'} ·{' '}
              {new Date(data.checked_at).toLocaleString()} · System email{' '}
              {data.email_enabled ? 'enabled' : 'off'}
            </p>
            <div className="grid gap-3 md:grid-cols-2">
              {data.checks.map((c) => (
                <Card key={c.name} className="flex items-start gap-3 p-4">
                  {c.ok ? (
                    <CheckCircle2 size={18} className="shrink-0 text-success" />
                  ) : (
                    <AlertTriangle size={18} className="shrink-0 text-warning" />
                  )}
                  <div className="flex-1">
                    <h3 className="font-medium text-sm">{c.name}</h3>
                    <p className="mt-1 text-xs text-text-muted">
                      {c.detail}
                      {c.latency_ms != null && ' · ' + c.latency_ms + ' ms'}
                    </p>
                  </div>
                  <span className={c.ok ? 'text-success text-xs' : 'text-warning text-xs'}>
                    {c.ok ? 'Pass' : 'Review'}
                  </span>
                </Card>
              ))}
            </div>
          </>
        )
      )}
      <Card className="space-y-2 p-4 text-sm text-text-secondary">
        <h3 className="font-medium text-text-primary">Before changing versions</h3>
        <p>
          Checks compare the current database with the {APP_VERSION} stack. Verify the target
          release requirements and free space on the Docker and database hosts separately.
        </p>
        <p>
          Take and test an installation backup including database, Git store and OpenBao recovery
          material. Router backups alone cannot restore TOD.
        </p>
        <p>The ZIP contains version, time and aggregate checks only. Review it before sharing.</p>
      </Card>
    </div>
  )
}
