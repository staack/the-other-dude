import { z } from 'zod'

const preview = z.strictObject({
  format: z.literal('tod-dude-v1'),
  tenant: z.uuid(),
  devices: z
    .array(
      z.strictObject({
        hostname: z
          .string()
          .trim()
          .min(1)
          .max(128)
          .regex(/^[^\p{Cc}\p{Cf}]+$/u),
        ip_address: z.ipv4(),
        upstream_ip: z.ipv4().optional(),
      }),
    )
    .min(1)
    .max(500),
})
export type Candidate = z.infer<typeof preview>['devices'][number]

export function parsePreview(text: string, tenant: string) {
  const data = preview.parse(JSON.parse(text))
  if (data.tenant !== tenant) throw new Error('Wrong organization')
  const names = new Set(data.devices.map((d) => d.hostname.toLowerCase()))
  const ips = new Set(data.devices.map((d) => d.ip_address))
  if (names.size !== data.devices.length || ips.size !== data.devices.length)
    throw new Error('Repeated name or address')
  return data.devices
}

export function inventoryConflicts(rows: Candidate[], inventory: Candidate[]) {
  const names = new Set(inventory.map((d) => d.hostname.toLowerCase()))
  const ips = new Set(inventory.map((d) => d.ip_address.split('/')[0]))
  return new Set(
    rows
      .filter((d) => names.has(d.hostname.toLowerCase()) || ips.has(d.ip_address))
      .map((d) => d.ip_address),
  )
}

// The license covers the entire installation. Tenant inventory alone undercounts it.
export function licenseProjection(
  license: {
    actual_devices: number
    licensed_devices: number | null
    unlimited: boolean
    key_invalid: boolean
  } | null,
  selected: number,
) {
  const unknown = {
    warning: true,
    text: 'License status unavailable. Verify capacity before adding devices.',
  }
  if (
    !license ||
    !Number.isSafeInteger(license.actual_devices) ||
    license.actual_devices < 0 ||
    typeof license.key_invalid !== 'boolean'
  )
    return unknown
  const total = license.actual_devices + selected
  const limit = license.licensed_devices
  if (license.key_invalid)
    return {
      warning: true,
      text: 'Stored license failed verification. Check the license before adding devices.',
    }
  if (limit === null && license.unlimited === true)
    return { warning: false, text: `Projected installation total: ${total} devices · Unlimited` }
  if (limit === null || !Number.isSafeInteger(limit) || limit < 0 || license.unlimited !== false)
    return unknown
  return {
    warning: total > limit,
    text: `Projected installation total: ${total} / ${limit} devices · ${total > limit ? `Over limit by ${total - limit}` : `${limit - total} remaining`}`,
  }
}
