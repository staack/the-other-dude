import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { SrpUpgradeDialog } from '../auth/SrpUpgradeDialog'
import { SettingsPage } from '../settings/SettingsPage'
import { ChangePasswordForm } from '../settings/ChangePasswordForm'
import { keyStore } from '@/lib/crypto/keyStore'
import { authApi } from '@/lib/api'
import { proveAccount } from '@/lib/crypto/accountProof'

const fixtures = vi.hoisted(() => ({
  email: 'person@example.invalid', key: new Uint8Array(16).fill(1), logout: vi.fn(), navigate: vi.fn(),
}))
vi.mock('@/lib/version', () => ({ APP_VERSION: 'fixture' }))
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => fixtures.navigate, Link: ({ children }: { children: React.ReactNode }) => <span>{children}</span> }))
vi.mock('@/lib/auth', () => ({ isSuperAdmin: () => false, isTenantAdmin: () => false, useAuth: () => ({
  user: { auth_version: 2, email: fixtures.email, role: 'viewer' }, logout: fixtures.logout,
}) }))
vi.mock('@/lib/api', () => ({ authApi: { registerSRP: vi.fn(), changePassword: vi.fn() } }))
vi.mock('@/lib/crypto/keyStore', () => ({ keyStore: { hasSecretKey: vi.fn(), storeSecretKey: vi.fn(), deleteSecretKey: vi.fn() } }))
vi.mock('@/lib/crypto/registration', () => ({
  performRegistration: async () => ({ secretKeyRaw: fixtures.key, secretKey: 'kit', srpRegistration: {}, keyBundle: {} }),
}))
vi.mock('@/lib/crypto/accountProof', () => ({
  proveAccount: vi.fn(async () => ({ token: 'fresh', secretKeyBytes: fixtures.key, bundle: { public_key: 'public' }, auk: {} })),
  decodeBase64: () => new Uint8Array(),
}))
vi.mock('@/lib/crypto/keys', () => ({ deriveKeysInWorker: async () => ({ srpX: new Uint8Array(32), auk: {} }) }))
vi.mock('@/lib/crypto/srp', () => ({ computeVerifier: () => 'fixture' }))
vi.mock('../auth/EmergencyKitDialog', () => ({ EmergencyKitDialog: () => <p>Fixture Emergency Kit</p> }))

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('crypto', {
    getRandomValues: (bytes: Uint8Array) => bytes.fill(1),
    subtle: { unwrapKey: async () => ({}), wrapKey: async () => new ArrayBuffer(32) },
  })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('device persistence choices', () => {
  it('forgets a remembered account without ending its current session', async () => {
    vi.mocked(keyStore.hasSecretKey).mockResolvedValue(true)
    render(<SettingsPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Forget this device' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Forget this device' })).toBeNull())
    expect(keyStore.deleteSecretKey).toHaveBeenCalledWith(fixtures.email)
    expect(fixtures.logout).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Secret Key from your Emergency Kit')).toBeInTheDocument()
  })

  it.each([false, true])('enrollment honors the remember choice (%s)', async remember => {
    render(<SrpUpgradeDialog open email={fixtures.email} password="fixture" onComplete={vi.fn()} onCancel={vi.fn()} />)
    const choice = screen.getByRole('checkbox', { name: 'Remember this device' })
    expect(choice).not.toBeChecked()
    if (remember) fireEvent.click(choice)
    fireEvent.click(screen.getByRole('button', { name: 'Upgrade Now' }))
    await screen.findByText('Fixture Emergency Kit')
    if (remember) expect(keyStore.storeSecretKey).toHaveBeenCalledWith(fixtures.email, fixtures.key, 'fixture')
    else expect(keyStore.storeSecretKey).not.toHaveBeenCalled()
  })

  it.each([false, true])('a password change retains the device choice (%s)', async remembered => {
    const current = 'Fixture-old-credential'
    const next = 'Sample64!oblong-marten?Valley903'
    render(<ChangePasswordForm remembered={remembered} />)
    fireEvent.change(screen.getByLabelText('Current Password'), { target: { value: current } })
    if (!remembered) {
      fireEvent.change(screen.getByLabelText('Secret Key from your Emergency Kit'), { target: { value: 'fixture-kit' } })
    }
    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: next } })
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: next } })
    fireEvent.click(screen.getByRole('button', { name: 'Change Password' }))
    await waitFor(() => expect(fixtures.logout).toHaveBeenCalled())
    expect(proveAccount).toHaveBeenCalledWith(fixtures.email, current, 'change-password', remembered ? '' : 'fixture-kit')
    const [payload] = vi.mocked(authApi.changePassword).mock.calls[0]
    expect(payload.reauth_token).toBe('fresh')
    expect(payload).not.toHaveProperty('new_password')
    expect(payload).not.toHaveProperty('current_password')
    if (remembered) expect(keyStore.storeSecretKey).toHaveBeenCalledWith(fixtures.email, fixtures.key, next, true)
    else expect(keyStore.storeSecretKey).not.toHaveBeenCalled()
  })
})
