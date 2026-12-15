import { authApi } from '../api'
import { keyStore } from './keyStore'
import { deriveKeysInWorker } from './keys'
import { parseSecretKey } from './secretKey'
import { SRPClient } from './srp'

export const decodeBase64 = (s: string) => Uint8Array.from(atob(s), c => c.charCodeAt(0))

export async function proveAccount(email: string, password: string, purpose: 'change-password' | 'delete-account', manualKey?: string) {
  const secretKeyBytes = manualKey ? parseSecretKey(manualKey) : await keyStore.getSecretKey(email, password)
  if (!secretKeyBytes) throw new Error('Enter the Secret Key from your Emergency Kit.')
  const init = await authApi.srpInit(email, purpose)
  const { auk, srpX } = await deriveKeysInWorker({
    masterPassword: password, secretKeyBytes, email, accountId: email,
    pbkdf2Salt: decodeBase64(init.pbkdf2_salt), hkdfSalt: decodeBase64(init.hkdf_salt),
  })
  const client = new SRPClient(email)
  const { clientProof } = await client.computeSession(srpX, init.salt, init.server_public)
  const result = await authApi.srpVerify({
    email, session_id: init.session_id, client_public: client.getPublicEphemeral(), client_proof: clientProof,
  })
  if (!result.reauth_token || !await client.verifyServerProof(result.server_proof)) {
    throw new Error('Account authentication failed.')
  }
  return { token: result.reauth_token, bundle: result.encrypted_key_set, auk, secretKeyBytes }
}
