import type { WirelessLatest, WirelessMetricPoint } from '@/lib/api'

export interface WirelessInterfaceSection {
  interfaceName: string
  latest: WirelessLatest | undefined
  history: WirelessMetricPoint[]
}

export function groupWirelessMetrics(
  latest: WirelessLatest[] = [],
  history: WirelessMetricPoint[] = [],
): WirelessInterfaceSection[] {
  const sections = new Map<string, WirelessInterfaceSection>()
  for (const radio of latest) {
    if (!sections.has(radio.interface)) {
      sections.set(radio.interface, { interfaceName: radio.interface, latest: radio, history: [] })
    }
  }
  for (const sample of history) {
    const section = sections.get(sample.interface)
    if (section) {
      section.history.push(sample)
    } else {
      sections.set(sample.interface, {
        interfaceName: sample.interface,
        latest: undefined,
        history: [sample],
      })
    }
  }
  return [...sections.values()]
}
