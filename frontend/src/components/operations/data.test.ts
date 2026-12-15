import { describe, expect, it } from 'vitest'
import type { FleetDevice, HealthMetricPoint, InterfaceMetricPoint } from '@/lib/api'
import { samples, tenantDevices, percent } from './data'

describe('Operations', () => {
  it('only selects devices from the active organization', () => {
    const rows = [{ id: 'a', tenant_id: 'west' }, { id: 'b', tenant_id: 'east' }] as FleetDevice[]
    expect(tenantDevices(rows, 'east')).toEqual([rows[1]])
    expect(tenantDevices(rows, 'other')).toEqual([])
  })

  it('distinguishes a measured zero from missing data', () => {
    expect(percent(0)).toBe('0%')
    expect(percent(null)).toBe('—')
    const end = Date.parse('2026-12-15T19:00:15Z')
    const bucket = '2026-12-15T18:58:00Z'
    const health = [{ bucket, avg_cpu: 0, avg_mem_pct: 25 }] as HealthMetricPoint[]
    const traffic = [{ bucket, avg_rx_bps: 1_500_000, avg_tx_bps: 0 }] as InterfaceMetricPoint[]
    const points = samples(1, end, health, traffic)
    expect(points.at(-3)).toMatchObject({ CPU: 0, Memory: 25, RX: 1.5, TX: 0 })
    expect(points.at(-2)).toMatchObject({ CPU: null, Memory: null, RX: null, TX: null })
    expect(points.at(-1)?.time).toBe(end - 15_000)
  })

  it.each([[1, 1], [6, 5], [24, 15]] as const)('aligns %i hours to the API buckets', (hours, minutes) => {
    const rows = samples(hours, Date.parse('2026-12-15T13:16:15Z'), [], [])
    expect(rows[1].time - rows[0].time).toBe(minutes * 60_000)
    expect(rows[0].time % (minutes * 60_000)).toBe(0)
  })
})
