import { describe, expect, it } from 'vitest'
import { bucketMs, forecast, samples } from './forecast'

const end = Date.UTC(2026, 11, 17)
function series(dayValue: (day: number) => number | null) {
  return Array.from({ length: samples }, (_, i) => ({
    bucket: new Date(end + (i - samples) * bucketMs).toISOString(),
    value: dayValue(Math.floor(i / 4)),
  }))
}
describe('capacity forecasts', () => {
  it('projects daily averages and ignores duplicate or partial buckets', () => {
    const data = series((day) => 50 + day)
    expect(
      forecast([...data, ...data, { bucket: new Date(end).toISOString(), value: 95 }], end),
    ).toMatchObject({
      latest: 77,
      coverage: 100,
      status: '~13d to 90%',
      fit: 1,
    })
  })
  it('withholds forecasts after an outage or stale data', () => {
    expect(
      forecast(
        series((d) => (d === 6 || d === 7 ? null : d)),
        end,
      ).status,
    ).toBe('Insufficient coverage')
    expect(forecast(series((d) => d).slice(0, -1), end).status).toBe('Insufficient coverage')
    expect(forecast([], end).coverage).toBe(0)
  })
  it('distinguishes declining, flat, noisy, distant and over-limit trends', () => {
    expect(
      forecast(
        series((d) => 80 - d),
        end,
      ).status,
    ).toBe('Declining')
    expect(
      forecast(
        series(() => 21),
        end,
      ).status,
    ).toBe('Stable')
    expect(
      forecast(
        series((d) => (d % 2 ? 30 : 80)),
        end,
      ).status,
    ).toBe('Uncertain trend')
    expect(
      forecast(
        series((d) => 10 + d / 10),
        end,
      ).status,
    ).toBe('Beyond 90 days')
    expect(
      forecast(
        series(() => 90),
        end,
      ).status,
    ).toBe('At or above 90%')
  })
})

it('changes the planning target without changing observations', () => {
  const data = series((d) => 50 + d)
  expect(forecast(data, end, 80).status).toBe('~3d to 80%')
  expect(forecast(data, end, 75).status).toBe('At or above 75%')
  expect(forecast(data, end, 100).status).toBe('~23d to 100%')
  expect(forecast(data, end, 80).daily).toHaveLength(28)
})
