// TOD's 28-day metrics API window uses six-hour UTC buckets.
export const bucketMs = 6 * 3600 * 1000
export const samples = 28 * 4
export type Point = { bucket: string; value: number | null }

export function forecast(points: Point[], end: number, target = 90) {
  const slots = new Map<number, number>()
  for (const { bucket, value } of points) {
    const slot = (Date.parse(bucket) - end) / bucketMs + samples
    if (
      Number.isInteger(slot) &&
      slot >= 0 &&
      slot < samples &&
      value !== null &&
      Number.isFinite(value) &&
      value >= 0
    )
      slots.set(slot, value)
  }
  const coverage = Math.round((100 * slots.size) / samples)
  const daily: { x: number; y: number }[] = []
  for (let i = 0; i < 28; i++) {
    const day = Array.from({ length: 4 }, (_, j) => slots.get(4 * i + j)).filter(
      (v): v is number => v !== undefined,
    )
    if (day.length >= 3) daily.push({ x: i, y: day.reduce((a, b) => a + b, 0) / day.length })
  }
  const latest = daily.at(-1)?.y
  const info = { coverage, latest, daily }
  if (
    slots.size < 0.8 * samples ||
    daily.length < 23 ||
    daily[0].x > 1 ||
    daily.at(-1)?.x !== 27 ||
    daily.some((d, i) => i > 0 && d.x - daily[i - 1].x > 2) ||
    !slots.has(samples - 1)
  )
    return { ...info, status: 'Insufficient coverage' }
  if (latest !== undefined && latest >= target) return { ...info, status: `At or above ${target}%` }
  const meanX = daily.reduce((s, d) => s + d.x, 0) / daily.length
  const meanY = daily.reduce((s, d) => s + d.y, 0) / daily.length
  const variance = daily.reduce((s, d) => s + (d.x - meanX) ** 2, 0)
  const slope = daily.reduce((s, d) => s + (d.x - meanX) * (d.y - meanY), 0) / variance
  const residual = daily.reduce((s, d) => s + (d.y - meanY - slope * (d.x - meanX)) ** 2, 0)
  const spread = daily.reduce((s, d) => s + (d.y - meanY) ** 2, 0)
  const fit = spread > 0 ? 1 - residual / spread : 0
  if (spread < 0.000001) return { ...info, status: 'Stable' }
  if (fit < 0.6) return { ...info, status: 'Uncertain trend' }
  if (slope <= 0) return { ...info, status: 'Declining' }
  const days = Math.ceil((target - meanY) / slope + meanX - 27)
  const status =
    days <= 0 ? 'Review recent trend' : days > 90 ? 'Beyond 90 days' : `~${days}d to ${target}%`
  return { ...info, status, fit }
}
