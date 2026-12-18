import { describe, expect, it } from 'vitest'
import { licenseProjection, parsePreview, inventoryConflicts } from './dude'

const tenant = '00000000-0000-4000-8000-000000000001'
const row = { hostname: 'Quarry AP', ip_address: '192.0.2.10' }
function file(...devices: unknown[]) {
  return JSON.stringify({ format: 'tod-dude-v1', tenant, devices })
}
describe('Dude preview', () => {
  it('accepts normalized records for the target organization only', () => {
    expect(parsePreview(file(row), tenant)).toEqual([row])
    expect(() => parsePreview(file(row), 'another')).toThrow()
  })
  it('rejects malformed, duplicate, oversized and unexpected entries', () => {
    for (const text of [
      'invalid',
      file(),
      file(row, row),
      file({ ...row, ip_address: '999.0.0.1' }),
      file({ ...row, script: 'ignored' }),
      file(...Array(501).fill(row)),
    ]) {
      expect(() => parsePreview(text, tenant)).toThrow()
    }
  })
  it('excludes addresses and case-insensitive name collisions', () => {
    const other = { hostname: 'Another', ip_address: '192.0.2.1' }
    expect(
      inventoryConflicts([row, other], [{ hostname: 'quarry ap', ip_address: '192.0.2.1/32' }]),
    ).toEqual(new Set([row.ip_address, other.ip_address]))
  })
})

describe('installation-wide license projection', () => {
  const status = {
    actual_devices: 249,
    licensed_devices: 250,
    unlimited: false,
    key_invalid: false,
  }
  it('includes exactly 250 and warns above 250', () => {
    expect(licenseProjection(status, 1).warning).toBe(false)
    expect(licenseProjection(status, 2).text).toContain('Over limit by 1')
  })
  it('distinguishes unlimited, invalid and missing status', () => {
    expect(
      licenseProjection({ ...status, unlimited: true, licensed_devices: null }, 1000).warning,
    ).toBe(false)
    expect(licenseProjection({ ...status, key_invalid: true }, 0).warning).toBe(true)
    expect(licenseProjection(null, 1).warning).toBe(true)
  })
})
