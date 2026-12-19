/**
 * Restore and rollback both reboot the router. These tests pin down that the
 * operator is told so, and has to say so, before anything is sent -- and that
 * a result other than "committed" is not reported as a success.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@/test/test-utils'
import { RestoreButton } from '@/components/config/RestoreButton'
import { RollbackAlert } from '@/components/config/RollbackAlert'

const mockRestore = vi.fn()
const mockRollback = vi.fn()
const mockPreview = vi.fn()
const mockToast = vi.fn()

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api')
  return {
    ...actual,
    configApi: {
      ...actual.configApi,
      restore: (...args: unknown[]) => mockRestore(...args),
      emergencyRollback: (...args: unknown[]) => mockRollback(...args),
      previewRestore: (...args: unknown[]) => mockPreview(...args),
    },
  }
})

vi.mock('@/components/ui/toast', () => ({
  toast: (...args: unknown[]) => mockToast(...args),
}))

const PREVIEW = {
  diff: { added: 1, removed: 1, modified: 0 },
  categories: [],
  warnings: [],
  validation: { valid: true, errors: [] },
}

function restoreDialog() {
  const onComplete = vi.fn()
  render(
    <RestoreButton
      tenantId="t-1"
      deviceId="d-1"
      commitSha="0123abcd"
      backupDate="19 Dec 2026"
      deviceHostname="r-a"
      open
      onOpenChange={vi.fn()}
      onComplete={onComplete}
    />,
  )
  return { onComplete }
}

beforeEach(() => {
  vi.clearAllMocks()
  mockPreview.mockResolvedValue(PREVIEW)
})

describe('RestoreButton', () => {
  it('warns that the router reboots and its whole configuration is replaced', async () => {
    restoreDialog()
    const warning = await screen.findByRole('alert')
    expect(warning).toHaveTextContent('This reboots the router and replaces its whole configuration')
    expect(warning).toHaveTextContent('offline for about a minute')
    expect(warning).toHaveTextContent('Nothing from the current configuration is merged in')
    expect(warning).toHaveTextContent('are not restored')
  })

  it('does not restore until the operator has acknowledged the warning', async () => {
    const user = userEvent.setup()
    restoreDialog()
    const proceed = await screen.findByRole('button', { name: 'Proceed with Restore' })
    expect(proceed).toBeDisabled()
    await user.click(proceed)
    expect(mockRestore).not.toHaveBeenCalled()

    mockRestore.mockResolvedValue({ status: 'committed', message: 'Config restored' })
    await user.click(screen.getByRole('checkbox', { name: /r-a will reboot/ }))
    expect(proceed).toBeEnabled()
    await user.click(proceed)
    await waitFor(() => expect(mockRestore).toHaveBeenCalledWith('t-1', 'd-1', '0123abcd', expect.any(Function)))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Config restored' })),
    )
  })

  it('cannot be forced through a failed preview without the acknowledgement', async () => {
    mockPreview.mockRejectedValue(new Error('preview down'))
    restoreDialog()
    expect(await screen.findByRole('button', { name: 'Proceed Anyway' })).toBeDisabled()
  })

  it('requires fresh acknowledgement after the background check refuses a restore', async () => {
    const user = userEvent.setup()
    mockRestore.mockResolvedValue({ status: 'refused', message: 'Firewall differs' })
    restoreDialog()
    await user.click(await screen.findByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: 'Proceed with Restore' }))
    await waitFor(() => expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'Restore refused', description: 'Firewall differs' }),
    ))
    expect(screen.getByRole('checkbox')).not.toBeChecked()
    expect(screen.getByRole('button', { name: 'Proceed with Restore' })).toBeDisabled()
  })

  it('shows why a restore was refused', async () => {
    const user = userEvent.setup()
    mockRestore.mockRejectedValue({
      response: { status: 409, data: { detail: 'Restore refused: the backup disables the SSH service.' } },
    })
    restoreDialog()
    await user.click(await screen.findByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: 'Proceed with Restore' }))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith({
        title: 'Restore refused',
        description: 'Restore refused: the backup disables the SSH service.',
        variant: 'destructive',
      }),
    )
  })

  it('reports a restore the router reverted as reverted, not restored', async () => {
    const user = userEvent.setup()
    mockRestore.mockResolvedValue({ status: 'reverted', message: 'The backup did not import' })
    restoreDialog()
    await user.click(await screen.findByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: 'Proceed with Restore' }))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith(
        expect.objectContaining({ title: 'Restore reverted', variant: 'destructive' }),
      ),
    )
  })
})

describe('RollbackAlert', () => {
  function banner(status = 'online') {
    render(<RollbackAlert tenantId="t-1" deviceId="d-1" deviceStatus={status} hasRecentPushAlert />)
  }

  it('says that rolling back reboots the router and asks before doing it', async () => {
    const user = userEvent.setup()
    banner()
    expect(screen.getByText(/This reboots the router/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Rollback Now' }))
    expect(mockRollback).not.toHaveBeenCalled()
    expect(screen.getByText(/Rolling back reboots the router/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(mockRollback).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Rollback Now' })).toBeInTheDocument()
  })

  it('rolls back after confirmation', async () => {
    const user = userEvent.setup()
    mockRollback.mockResolvedValue({ status: 'committed', message: 'Rolled back' })
    banner()
    await user.click(screen.getByRole('button', { name: 'Rollback Now' }))
    await user.click(screen.getByRole('button', { name: 'Reboot and roll back' }))
    await waitFor(() => expect(mockRollback).toHaveBeenCalledWith('t-1', 'd-1'))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith({ title: 'Rollback successful', description: 'Rolled back' }),
    )
  })

  it('does not call a rollback that failed a success', async () => {
    const user = userEvent.setup()
    mockRollback.mockResolvedValue({ status: 'failed', message: 'r-a did not come back' })
    banner()
    await user.click(screen.getByRole('button', { name: 'Rollback Now' }))
    await user.click(screen.getByRole('button', { name: 'Reboot and roll back' }))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith({
        title: 'Rollback failed',
        description: 'r-a did not come back',
        variant: 'destructive',
      }),
    )
  })

  it('shows the reason when the backup is not on the router', async () => {
    const user = userEvent.setup()
    mockRollback.mockRejectedValue({
      response: { status: 409, data: { detail: 'The pre-push backup is not on r-a.' } },
    })
    banner()
    await user.click(screen.getByRole('button', { name: 'Rollback Now' }))
    await user.click(screen.getByRole('button', { name: 'Reboot and roll back' }))
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith({
        title: 'Rollback failed',
        description: 'The pre-push backup is not on r-a.',
        variant: 'destructive',
      }),
    )
  })

  it('offers no button while the device is offline', () => {
    banner('offline')
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByText(/recover it on site/)).toBeInTheDocument()
  })
})
