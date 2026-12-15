import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuth } from '../auth'
import { authApi } from '../api'
import { keyStore } from '../crypto/keyStore'
import { formatSecretKey } from '../crypto/secretKey'
import { proveAccount } from '../crypto/accountProof'

vi.mock('../api', () => ({
  authApi: { srpInit: vi.fn(), srpVerify: vi.fn(), me: vi.fn() },
}))
vi.mock('../crypto/keyStore', () => ({
  keyStore: {
    getSecretKey: vi.fn(), storeSecretKey: vi.fn(), deleteSecretKey: vi.fn(), setAUK: vi.fn(), clearAll: vi.fn(),
  },
}))
vi.mock('../crypto/keys', () => ({ deriveKeysInWorker: async () => ({ auk: {}, srpX: new Uint8Array(32) }) }))
vi.mock('../crypto/registration', () => ({ assertWebCryptoAvailable: vi.fn() }))
vi.mock('../crypto/srp', () => ({
  SRPClient: class {
    async computeSession() { return { clientProof: 'fixture' } }
    getPublicEphemeral() { return 'fixture' }
    async verifyServerProof() { return true }
  },
}))

const email = 'person@example.invalid'
const password = 'fixture-password'
const raw = new Uint8Array(16).fill(1)
const manual = formatSecretKey(raw)

describe('remembering a device', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(keyStore.getSecretKey).mockResolvedValue(null)
    vi.mocked(authApi.srpInit).mockResolvedValue({
      salt: '', server_public: '', session_id: '', pbkdf2_salt: '', hkdf_salt: '',
    })
    vi.mocked(authApi.srpVerify).mockResolvedValue({
      server_proof: 'fixture', reauth_token: 'fresh', access_token: '', encrypted_key_set: null, token_type: 'bearer',
    })
  })
  it('lets a new device use an Emergency Kit without storing a key by default', async () => {
    await useAuth.getState().srpLogin(email, password, manual)
    expect(authApi.me).toHaveBeenCalled()
    expect(keyStore.storeSecretKey).not.toHaveBeenCalled()
  })
  it('saves the key using the supplied password after explicit opt-in', async () => {
    await useAuth.getState().srpLogin(email, password, manual, true)
    expect(keyStore.storeSecretKey).toHaveBeenCalledWith(email, raw, password, false)
  })
  it('rewrites an existing legacy record only after successful authentication', async () => {
    vi.mocked(keyStore.getSecretKey).mockResolvedValue(raw)
    vi.mocked(authApi.srpVerify).mockRejectedValueOnce(new Error('fixture authentication failure'))
    await expect(useAuth.getState().srpLogin(email, password)).rejects.toThrow()
    expect(keyStore.storeSecretKey).not.toHaveBeenCalled()
    await useAuth.getState().srpLogin(email, password)
    expect(keyStore.storeSecretKey).toHaveBeenCalledWith(email, raw, password, true)
  })
  it('uses a manual Secret Key for fresh account proof without remembering it', async () => {
    const proof = await proveAccount(email, password, 'change-password', manual)
    expect(proof.secretKeyBytes).toEqual(raw)
    expect(proof.token).toEqual('fresh')
    expect(keyStore.getSecretKey).not.toHaveBeenCalled()
    expect(keyStore.storeSecretKey).not.toHaveBeenCalled()
  })
})
