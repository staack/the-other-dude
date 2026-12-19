/**
 * DeviceIdentityPanel -- the changed-certificate state and the accept actions.
 *
 * Accepting a new identity tells TOD to send a router's credentials to a new
 * key, so the tests pin down what the operator is shown before confirming and
 * exactly what is sent.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@/test/test-utils'
import type { DeviceResponse } from '@/lib/api'
import { DeviceIdentityPanel } from '@/components/fleet/DeviceIdentityPanel'

const mockAccept = vi.fn()

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api')
  return {
    ...actual,
    devicesApi: {
      ...actual.devicesApi,
      acceptIdentity: (...args: unknown[]) => mockAccept(...args),
    },
  }
})

const PINNED = 'aa'.repeat(32)
const OBSERVED = 'bb'.repeat(32)
const OBSERVED_CERT = 'cc'.repeat(32)
const SSH = 'SHA256:5K3fOrK0examplehostkey'

function device(overrides: Partial<DeviceResponse> = {}): DeviceResponse {
  return {
    id: 'dev-1',
    hostname: 'r-a',
    ip_address: '192.0.2.1',
    api_port: 8728,
    api_ssl_port: 8729,
    model: null,
    serial_number: null,
    firmware_version: null,
    routeros_version: '7.23.7',
    uptime_seconds: null,
    last_seen: null,
    latitude: null,
    longitude: null,
    status: 'online',
    tls_mode: 'auto',
    device_type: 'routeros',
    snmp_port: null,
    snmp_version: null,
    snmp_profile_id: null,
    credential_profile_id: null,
    board_name: null,
    tags: [],
    groups: [],
    site_id: null,
    site_name: null,
    sector_id: null,
    sector_name: null,
    created_at: '2026-01-01T00:00:00Z',
    tls_pin_fingerprint: PINNED,
    ssh_host_key_fingerprint: SSH,
    ...overrides,
  }
}

const changed = () =>
  device({
    status: 'offline',
    poll_error_kind: 'certificate_changed',
    tls_observed_fingerprint: OBSERVED,
    tls_observed_cert_fingerprint: OBSERVED_CERT,
    tls_cert_changed_at: '2026-12-19T07:00:00Z',
  })

describe('DeviceIdentityPanel', () => {
  beforeEach(() => {
    mockAccept.mockReset()
    mockAccept.mockResolvedValue({ device_id: 'dev-1', tls_certificate: null, ssh_host_key: null })
  })

  it('renders nothing for a device with no pinned identity', () => {
    const { container } = render(
      <DeviceIdentityPanel
        tenantId="t-1"
        device={device({ tls_pin_fingerprint: null, ssh_host_key_fingerprint: null })}
        canAccept
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the pinned fingerprints while nothing is wrong', () => {
    render(<DeviceIdentityPanel tenantId="t-1" device={device()} canAccept />)

    expect(screen.getByTestId('device-identity')).toBeInTheDocument()
    expect(screen.getByText(PINNED)).toBeInTheDocument()
    expect(screen.getByText(SSH)).toBeInTheDocument()
    expect(screen.queryByTestId('certificate-changed')).not.toBeInTheDocument()
    expect(screen.queryByTestId('button-accept-certificate')).not.toBeInTheDocument()
  })

  it('shows a changed certificate with all three fingerprints', () => {
    render(<DeviceIdentityPanel tenantId="t-1" device={changed()} canAccept />)

    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(/certificate changed/i)
    expect(alert).toHaveTextContent(/no login has been sent/i)
    expect(alert).toHaveTextContent(PINNED)
    expect(alert).toHaveTextContent(OBSERVED)
    expect(alert).toHaveTextContent(OBSERVED_CERT)
  })

  it('gives a viewer the state but no way to accept', () => {
    render(<DeviceIdentityPanel tenantId="t-1" device={changed()} canAccept={false} />)

    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.queryByTestId('button-accept-certificate')).not.toBeInTheDocument()

    render(<DeviceIdentityPanel tenantId="t-1" device={device()} canAccept={false} />)
    expect(screen.queryByTestId('button-accept-host-key')).not.toBeInTheDocument()
  })

  it('accepts the certificate only after confirmation, naming the fingerprint shown', async () => {
    const user = userEvent.setup()
    render(<DeviceIdentityPanel tenantId="t-1" device={changed()} canAccept />)

    await user.click(screen.getByTestId('button-accept-certificate'))
    expect(mockAccept).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toHaveTextContent(OBSERVED_CERT)

    await user.click(screen.getByTestId('button-confirm-accept-identity'))
    await waitFor(() => expect(mockAccept).toHaveBeenCalledTimes(1))
    expect(mockAccept).toHaveBeenCalledWith('t-1', 'dev-1', {
      tls_certificate: true,
      ssh_host_key: false,
      expected_tls_fingerprint: OBSERVED,
    })
  })

  it('cancelling the confirmation sends nothing', async () => {
    const user = userEvent.setup()
    render(<DeviceIdentityPanel tenantId="t-1" device={changed()} canAccept />)

    await user.click(screen.getByTestId('button-accept-certificate'))
    await user.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(mockAccept).not.toHaveBeenCalled()
  })

  it('accepts a new SSH host key without touching the certificate pin', async () => {
    const user = userEvent.setup()
    render(<DeviceIdentityPanel tenantId="t-1" device={device()} canAccept />)

    await user.click(screen.getByTestId('button-accept-host-key'))
    expect(screen.getByRole('dialog')).toHaveTextContent(SSH)
    await user.click(screen.getByTestId('button-confirm-accept-identity'))

    await waitFor(() => expect(mockAccept).toHaveBeenCalledTimes(1))
    expect(mockAccept).toHaveBeenCalledWith('t-1', 'dev-1', {
      tls_certificate: false,
      ssh_host_key: true,
    })
  })
})
