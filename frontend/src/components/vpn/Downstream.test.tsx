import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { api, type VpnPeerResponse } from '@/lib/api'
import { Downstream } from './Downstream'

vi.mock('@/lib/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))
it('prefills a saved Dude address and keeps enrollment separate from discovery', async () => {
  const target = {
    name: 'Remote AP',
    address: '192.168.2.4',
    alias: '10.10.1.254',
    id: 'target',
    device_id: null,
    apply: ['apply'],
    remove: ['remove'],
  }
  let reserved = false
  vi.mocked(api.get).mockImplementation(async (url) => ({
    data: url.endsWith('/dude')
      ? { devices: [{ id: 3, name: target.name, ip: target.address }], maps: [] }
      : reserved
        ? [target]
        : [],
  }))
  vi.mocked(api.post).mockImplementation(async (url) => {
    if (url.endsWith('targets')) reserved = true
    return { data: { ping: true, sys_object_id: '1.3.6', sys_name: 'AP' } }
  })
  const peer = {
    id: 'peer',
    is_enabled: true,
    assigned_ip: '10.10.1.2/24',
    device_hostname: 'Gateway',
  } as VpnPeerResponse
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Downstream tenant="org" peers={[peer]} />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByText('Downstream monitoring'))
  fireEvent.change(screen.getByLabelText('Monitoring gateway'), { target: { value: 'peer' } })
  fireEvent.change(await screen.findByLabelText('Choose imported device'), {
    target: { value: '3' },
  })
  expect(screen.getByDisplayValue(target.address)).toBeTruthy()
  expect(api.post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Reserve address'))
  fireEvent.click(await screen.findByText(/→ 10.10.1.254/))
  const enroll = screen.getByText('Enroll and start polling')
  expect(enroll).toBeDisabled()
  const input = screen.getByLabelText('Read-only SNMP v2c community')
  fireEvent.change(input, { target: { value: 'fixture' } })
  fireEvent.click(screen.getByText('Test ping and SNMP'))
  await waitFor(() => expect(enroll).toBeEnabled())
  expect(api.post).toHaveBeenLastCalledWith(
    '/api/tenants/org/vpn/peers/peer/targets/target/probe',
    { community: 'fixture', enroll: false },
  )
  fireEvent.change(input, { target: { value: 'changed' } })
  expect(enroll).toBeDisabled()
})
