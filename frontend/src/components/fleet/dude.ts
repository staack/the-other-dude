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
