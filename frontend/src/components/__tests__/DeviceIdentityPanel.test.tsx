/**
 * DeviceIdentityPanel -- the changed-certificate and changed-host-key states
 * and the accept actions.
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
const SSH_NEW = 'SHA256:k81TZ4zLexamplechangedkey'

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

const hostKeyChanged = () =>
  device({
    ssh_host_key_observed_fingerprint: SSH_NEW,
    ssh_host_key_changed_at: '2026-12-19T10:00:00Z',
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
    // Nothing was refused, so there is no key to accept: the action that
    // used to clear the pin for whatever answered next is gone.
    expect(screen.queryByTestId('host-key-changed')).not.toBeInTheDocument()
    expect(screen.queryByTestId('button-accept-host-key')).not.toBeInTheDocument()
  })

  it('shows a changed SSH host key next to the pinned one', () => {
    render(<DeviceIdentityPanel tenantId="t-1" device={hostKeyChanged()} canAccept />)

    const alert = screen.getByTestId('host-key-changed')
    expect(alert).toHaveTextContent(/ssh host key changed/i)
    expect(alert).toHaveTextContent(/refused before any login is sent/i)
    expect(alert).toHaveTextContent(SSH_NEW)
    expect(alert).toHaveTextContent(SSH)
    // The certificate is fine: the device keeps polling and says so.
    expect(screen.queryByTestId('certificate-changed')).not.toBeInTheDocument()
    expect(screen.getByTestId('device-identity')).toHaveTextContent(PINNED)
  })

  it('shows a changed host key for a device that has no certificate pin', () => {
    render(
      <DeviceIdentityPanel
        tenantId="t-1"
        device={{ ...hostKeyChanged(), tls_pin_fingerprint: null }}
        canAccept
      />,
    )
    expect(screen.getByTestId('host-key-changed')).toHaveTextContent(SSH_NEW)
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

    render(<DeviceIdentityPanel tenantId="t-1" device={hostKeyChanged()} canAccept={false} />)
    expect(screen.getByTestId('host-key-changed')).toHaveTextContent(SSH_NEW)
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

  it('accepts exactly the SSH host key that was shown, after confirmation', async () => {
    const user = userEvent.setup()
    render(<DeviceIdentityPanel tenantId="t-1" device={hostKeyChanged()} canAccept />)

    await user.click(screen.getByTestId('button-accept-host-key'))
    expect(mockAccept).not.toHaveBeenCalled()
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent(SSH_NEW)
    expect(dialog).toHaveTextContent(SSH)
    await user.click(screen.getByTestId('button-confirm-accept-identity'))

    await waitFor(() => expect(mockAccept).toHaveBeenCalledTimes(1))
    // The certificate pin is left alone, and the request names the key.
    expect(mockAccept).toHaveBeenCalledWith('t-1', 'dev-1', {
      tls_certificate: false,
      ssh_host_key: true,
      expected_ssh_fingerprint: SSH_NEW,
    })
  })

  it('cancelling the host key confirmation sends nothing', async () => {
    const user = userEvent.setup()
    render(<DeviceIdentityPanel tenantId="t-1" device={hostKeyChanged()} canAccept />)

    await user.click(screen.getByTestId('button-accept-host-key'))
    await user.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(mockAccept).not.toHaveBeenCalled()
  })

  it('offers both accepts separately when certificate and host key changed', async () => {
    const user = userEvent.setup()
    render(
      <DeviceIdentityPanel
        tenantId="t-1"
        device={{ ...changed(), ...hostKeyChanged(), status: 'offline' }}
        canAccept
      />,
    )

    expect(screen.getByTestId('certificate-changed')).toBeInTheDocument()
    expect(screen.getByTestId('host-key-changed')).toBeInTheDocument()

    await user.click(screen.getByTestId('button-accept-host-key'))
    await user.click(screen.getByTestId('button-confirm-accept-identity'))
    await waitFor(() => expect(mockAccept).toHaveBeenCalledTimes(1))
    expect(mockAccept.mock.calls[0][2]).toEqual({
      tls_certificate: false,
      ssh_host_key: true,
      expected_ssh_fingerprint: SSH_NEW,
    })
  })
})
