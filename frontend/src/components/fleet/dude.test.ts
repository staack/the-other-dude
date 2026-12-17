import { describe, expect, it } from 'vitest'
import { parsePreview, inventoryConflicts } from './dude'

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
