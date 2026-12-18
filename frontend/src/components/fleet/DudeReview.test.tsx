import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { DudeReview } from './DudeReview'
import { devicesApi } from '@/lib/api'

vi.mock('@/lib/settingsApi', () => ({
  getLicenseStatus: async () => ({
    actual_devices: 249,
    licensed_devices: 250,
    unlimited: false,
    key_invalid: false,
  }),
}))
vi.mock('@/lib/api', () => ({ devicesApi: { list: vi.fn() } }))
it('checks all inventory pages before enabling explicit selection', async () => {
  const tenant = '00000000-0000-4000-8000-000000000001'
  const row = { hostname: 'Quarry AP', ip_address: '192.0.2.10' }
  const other = { hostname: 'Core', ip_address: '192.0.2.1' }
  const onSelect = vi.fn()
  const list = vi.mocked(devicesApi.list)
  list.mockResolvedValueOnce({
    total: 2,
    items: [{ hostname: 'Switch', ip_address: '192.0.2.2' }],
  } as Awaited<ReturnType<typeof devicesApi.list>>)
  list.mockResolvedValueOnce({ total: 2, items: [other] } as Awaited<
    ReturnType<typeof devicesApi.list>
  >)
  render(<DudeReview tenant={tenant} onSelect={onSelect} disabled={false} />)
  const text = JSON.stringify({
    format: 'tod-dude-v1',
    tenant,
    devices: [{ ...row, upstream_ip: other.ip_address }, other],
  })
  fireEvent.change(screen.getByLabelText(/Open a JSON/), {
    target: { files: [{ size: text.length, text: async () => text }] },
  })
  await waitFor(() =>
    expect(screen.getByText('Core').closest('label')?.querySelector('input')).toBeDisabled(),
  )
  expect(screen.getByText(/Upstream · Core/)).toBeInTheDocument()
  expect(list).toHaveBeenCalledTimes(2)
  expect(onSelect).toHaveBeenLastCalledWith([])
  fireEvent.click(screen.getByText('Select eligible'))
  expect(onSelect).toHaveBeenLastCalledWith([row])
  expect(screen.getByText(/250 \/ 250 devices/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('Remove preview'))
  expect(onSelect).toHaveBeenLastCalledWith(null)
})
