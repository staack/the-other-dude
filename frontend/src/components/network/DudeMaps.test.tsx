import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { alertsApi } from '@/lib/alertsApi'
import type { FleetDevice } from '@/lib/api'
import { RuleDraft } from './DudeMaps'

vi.mock('@/lib/alertsApi', () => ({
  alertsApi: {
    getAlertRules: async () => [],
    getNotificationChannels: async () => [{ id: 'test', name: 'Lab', channel_type: 'email' }],
    createAlertRule: vi.fn(),
  },
}))
it('requires a new threshold and creates a disabled device-specific rule', async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RuleDraft
        tenant="org"
        device={{ id: 'device', hostname: 'Core' } as FleetDevice}
        metric="cpu_load"
        service={8}
        attempts={3}
        source="Log"
      />
    </QueryClientProvider>,
  )
  await screen.findByText('Lab (email)')
  const create = screen.getByText('Create disabled rule')
  fireEvent.click(create)
  expect(alertsApi.createAlertRule).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('Destination channel'), { target: { value: 'test' } })
  fireEvent.change(screen.getByLabelText('Threshold percent'), { target: { value: '85' } })
  fireEvent.click(create)
  await screen.findByText('Disabled rule saved in Alerts')
  expect(alertsApi.createAlertRule).toHaveBeenCalledWith(
    'org',
    expect.objectContaining({
      threshold: 85,
      enabled: false,
      duration_polls: 3,
      channel_ids: ['test'],
      device_id: 'device',
      metric: 'cpu_load',
    }),
  )
})

it('renders links and follows reciprocal submaps without recursion', async () => {
  const { ImportedLayout } = await import('./DudeMaps')
  const settings = { interval: 30, timeout: 5, attempts: 3, notifications: [] }
  const node = { id: 3, ref: 4, x: 20, y: 40, submap: false }
  const doc = {
    tenant: 'org',
    devices: [{ id: 4, ip: '192.0.2.4', name: 'Core' }],
    services: [],
    probes: [],
    notifications: [],
    maps: [
      {
        ...settings,
        id: 1,
        name: 'Local',
        nodes: [node, { id: 5, ref: 2, submap: true, x: 80, y: 40 }],
        links: [{ id: 6, source: 3, target: 5, interface: 2 }],
      },
      {
        ...settings,
        id: 2,
        name: 'Remote',
        nodes: [{ id: 7, ref: 1, submap: true, x: 80, y: 40 }],
        links: [],
      },
    ],
  }
  const { container } = render(<ImportedLayout doc={doc} fleet={[]} />)
  expect(container.querySelectorAll('line')).toHaveLength(1)
  fireEvent.click(screen.getByText('↗ Remote'))
  expect(container.querySelectorAll('line')).toHaveLength(0)
  fireEvent.click(screen.getByText('↗ Local'))
  expect(container.querySelectorAll('line')).toHaveLength(1)
})
