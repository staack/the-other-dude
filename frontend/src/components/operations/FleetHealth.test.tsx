import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { FleetHealth } from './FleetHealth'

const state = vi.hoisted(() => ({
  role: 'tenant_admin',
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}))
vi.mock('@/lib/api', () => ({ api: state, configHistoryApi: { getSnapshot: vi.fn() } }))
vi.mock('@/lib/auth', () => ({
  useAuth: () => ({ user: { role: state.role, tenant_id: 'test' } }),
  isTenantAdmin: () => state.role !== 'viewer',
  isSuperAdmin: () => state.role === 'super_admin',
}))
vi.mock('@/lib/store', () => ({ useUIStore: () => null }))
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: string }) => <span>{children}</span>,
}))
function show() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FleetHealth />
    </QueryClientProvider>,
  )
}
const device = {
  id: 'a',
  hostname: 'Relay',
  device_type: 'routeros',
  coverage: 'Stale metrics',
  backup: 'Overdue',
  drift: 'Changed',
  encryption_tier: 2,
  enabled: true,
  cron: '0 2 * * *',
}
beforeEach(() => {
  state.role = 'tenant_admin'
  state.get
    .mockReset()
    .mockResolvedValue({
      data: {
        devices: [device, { ...device, id: 'b', hostname: 'Switch', device_type: 'snmp' }],
        incidents: [{ root: 'a', members: ['a', 'b'] }],
      },
    })
  state.post.mockReset().mockResolvedValue({ data: [] })
})
it('requires an administrator and explicit organization selection', () => {
  state.role = 'viewer'
  show()
  expect(screen.getByRole('alert')).toHaveTextContent('administrator')
  state.role = 'super_admin'
  show()
  expect(screen.getByText(/Select an organization/)).toBeInTheDocument()
  expect(state.get).not.toHaveBeenCalled()
})
it('asks for the entire probable incident and excludes SNMP from backup actions', async () => {
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Timeline' }))
  await screen.findByText('No recorded activity.')
  expect(state.post).toHaveBeenCalledWith(
    '/api/tenants/test/operations/timeline',
    { devices: ['a', 'b'] },
    expect.anything(),
  )
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  fireEvent.click(screen.getByRole('button', { name: 'Backup health' }))
  expect(screen.getByText('Overdue')).toBeInTheDocument()
  expect(screen.queryByText('Switch')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Verify files' }))
  await waitFor(() =>
    expect(state.post).toHaveBeenCalledWith('/api/tenants/test/operations/a/verify'),
  )
})
