import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { SystemHealth } from './SystemHealth'

const state = vi.hoisted(() => ({ role: 'super_admin', get: vi.fn() }))
vi.mock('@/lib/api', () => ({ api: { get: state.get } }))
vi.mock('@/lib/auth', () => ({
  useAuth: () => ({ user: { role: state.role } }),
  isSuperAdmin: (user: { role: string }) => user.role === 'super_admin',
}))
vi.mock('recharts', () => ({
  ResponsiveContainer: () => null,
  LineChart: () => null,
  CartesianGrid: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
  Line: () => null,
}))

function show() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SystemHealth />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  state.role = 'super_admin'
  state.get.mockReset()
})

it('does not load global data for an organization administrator', () => {
  state.role = 'tenant_admin'
  show()
  expect(screen.getByRole('alert')).toBeInTheDocument()
  expect(state.get).not.toHaveBeenCalled()
})

it('distinguishes disabled monitoring from a failed refresh', async () => {
  state.get
    .mockResolvedValueOnce({ data: { status: 'disabled' } })
    .mockResolvedValue({ data: { status: 'unavailable' } })
  show()
  expect(await screen.findByText('Monitoring is off')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Metrics unavailable')
})

it('distinguishes down, absent and stale samples and sends the selected range', async () => {
  state.get.mockResolvedValue({
    data: {
      status: 'ready',
      end: 3600,
      step: 30,
      panels: {
        apiUp: [{ name: '', points: [[3600, 0]] }],
        pollerUp: [{ name: '', points: [[3570, 1]] }],
        requests: [],
        polls: null,
        availability: [],
        serverErrors: [],
      },
    },
  })
  show()
  expect(await screen.findByText('Down')).toBeInTheDocument()
  expect(screen.queryByText('Up')).not.toBeInTheDocument()
  expect(screen.getByText('—')).toBeInTheDocument()
  expect(screen.getByText('Query unavailable')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Poller status' }))
  fireEvent.change(screen.getByLabelText('Time range'), {
    target: { value: '7d' },
  })
  await waitFor(() =>
    expect(state.get).toHaveBeenCalledWith(
      '/api/system-health',
      expect.objectContaining({ params: { window: '7d', view: 'poller' } }),
    ),
  )
})

it('shows tunnel health without Prometheus', async () => {
  state.get.mockResolvedValue({
    data: {
      status: 'disabled',
      tunnels: [{ name: 'Branch router', state: 'starting', age: null, attempts: 1 }],
    },
  })
  show()
  expect(await screen.findByText('Branch router')).toBeInTheDocument()
  expect(screen.getByText('Starting')).toBeInTheDocument()
  expect(screen.getByText('Recovery attempts 1')).toBeInTheDocument()
  expect(screen.getByText('Handshake age —')).toBeInTheDocument()
})
