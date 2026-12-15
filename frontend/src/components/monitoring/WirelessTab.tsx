import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  XAxis,
  CartesianGrid,
} from 'recharts'
import { metricsApi, type WirelessMetricPoint } from '@/lib/api'
import { groupWirelessMetrics, type WirelessInterfaceSection } from './wirelessMetrics'
import { TimeRangeSelector, getTimeRange, shouldAutoRefresh } from './TimeRangeSelector'
import { SignalBar } from './SignalBar'

interface WirelessTabProps {
  tenantId: string
  deviceId: string
  active?: boolean
}

function ClientCountMiniChart({ data }: { data: WirelessMetricPoint[] }) {
  const chartData = data.map((p) => ({
    bucket: p.bucket,
    clients: p.avg_clients ?? 0,
  }))

  return (
    <ResponsiveContainer width="100%" height={80}>
      <AreaChart data={chartData} margin={{ top: 2, right: 0, left: 0, bottom: 0 }}>
        <defs>
          <linearGradient id="client-grad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="hsl(var(--chart-6))" stopOpacity={0.3} />
            <stop offset="100%" stopColor="hsl(var(--chart-6))" stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border-default))" />
        <XAxis dataKey="bucket" hide />
        <Area
          type="monotone"
          dataKey="clients"
          stroke="hsl(var(--chart-6))"
          strokeWidth={1.5}
          fill="url(#client-grad)"
          dot={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  )
}

function WirelessInterfaceCard({ section }: { section: WirelessInterfaceSection }) {
  const { interfaceName, latest, history } = section

  return (
    <div className="rounded-lg border border-border bg-panel p-4 space-y-3">
      {/* Interface name header */}
      <h3 className="text-sm font-medium text-text-primary">{interfaceName}</h3>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {/* Signal strength */}
        <div className="space-y-1">
          <div className="text-xs text-text-muted">Signal Strength</div>
          {latest?.avg_signal != null ? (
            <SignalBar signal={latest.avg_signal} />
          ) : (
            <div className="text-sm text-text-muted">—</div>
          )}
        </div>

        {/* CCQ */}
        <div className="space-y-1">
          <div className="text-xs text-text-muted">CCQ</div>
          <div className="text-sm text-text-primary">
            {latest?.ccq != null ? `${latest.ccq}%` : '—'}
          </div>
        </div>

        {/* Frequency */}
        <div className="space-y-1">
          <div className="text-xs text-text-muted">Frequency</div>
          <div className="text-sm text-text-primary">
            {latest?.frequency != null ? `${latest.frequency} MHz` : '—'}
          </div>
        </div>

        {/* Client count */}
        <div className="space-y-1">
          <div className="text-xs text-text-muted">Connected Clients</div>
          <div className="flex items-baseline gap-3">
            <span className="text-2xl font-semibold tabular-nums text-text-primary">
              {latest?.client_count ?? '—'}
            </span>
          </div>
          {history.length > 0 && (
            <div className="mt-1">
              <ClientCountMiniChart data={history} />
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export function WirelessTab({ tenantId, deviceId, active = true }: WirelessTabProps) {
  const [timeRange, setTimeRange] = useState('6h')
  const [customStart, setCustomStart] = useState('')
  const [customEnd, setCustomEnd] = useState('')

  const { data: latestWireless, isLoading: latestLoading, isError: latestError } = useQuery({
    queryKey: ['metrics', 'wireless-latest', deviceId],
    queryFn: () => metricsApi.wirelessLatest(tenantId, deviceId),
    refetchInterval: 60_000,
    enabled: active,
  })

  const { data: historicalWireless, isLoading: historyLoading, isError: historyError } = useQuery({
    queryKey: ['metrics', 'wireless', deviceId, timeRange, customStart, customEnd],
    queryFn: () => {
      const { start, end } = getTimeRange(timeRange, customStart, customEnd)
      return metricsApi.wireless(tenantId, deviceId, start, end)
    },
    refetchInterval: shouldAutoRefresh(timeRange),
    enabled: active,
  })

  const handleCustomRangeChange = (start: string, end: string) => {
    setCustomStart(start)
    setCustomEnd(end)
  }

  const sections = useMemo(
    () => groupWirelessMetrics(latestWireless, historicalWireless),
    [latestWireless, historicalWireless],
  )

  const isLoading = latestLoading || historyLoading
  const hasError = latestError || historyError
  const hasNoData = !isLoading && !hasError && sections.length === 0
  const hasNoClients =
    !latestError && latestWireless != null && latestWireless.length > 0 &&
    latestWireless.every((radio) => radio.client_count === 0)

  return (
    <div className="space-y-4 mt-4">
      <TimeRangeSelector
        value={timeRange}
        onChange={setTimeRange}
        customStart={customStart}
        customEnd={customEnd}
        onCustomRangeChange={handleCustomRangeChange}
      />

      {hasError && (
        <div role="alert" className="rounded-lg border border-border bg-panel p-4 text-sm text-text-muted">
          Unable to load wireless monitoring data.
        </div>
      )}

      {isLoading ? (
        <div className="py-8 text-center">
          <span className="text-[9px] text-text-muted">Loading&hellip;</span>
        </div>
      ) : hasNoData ? (
        <div className="rounded-lg border border-border bg-panel p-8 text-center text-sm text-text-muted">
          No wireless monitoring data available yet.
        </div>
      ) : (
        <div className="space-y-4">
          {hasNoClients && (
            <p className="text-sm text-text-muted">No wireless clients connected.</p>
          )}
          {sections.map((section) => (
            <WirelessInterfaceCard key={section.interfaceName} section={section} />
          ))}
        </div>
      )}
    </div>
  )
}
