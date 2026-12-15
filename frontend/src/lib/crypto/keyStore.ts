/**
 * In-memory key lifecycle manager + IndexedDB for Secret Key persistence.
 *
 * SECURITY:
 * - Session keys (AUK, vaultKey, privateKey) are module-scope variables, NEVER exported directly.
 * - They are only accessible through the keyStore getter/setter functions.
 * - On logout or tab close, clearAll() nullifies them for garbage collection.
 * - CryptoKey objects are non-extractable — the browser enforces this.
 * - IndexedDB stores ONLY the encrypted Secret Key (for returning-user convenience).
 * - localStorage and sessionStorage are NEVER used for any key material.
 */

const DB_NAME = 'the-other-dude-keys';
const DB_VERSION = 1;
const STORE_NAME = 'secret-keys';

// Module-scope session keys — NEVER in state, localStorage, or sessionStorage
let _auk: CryptoKey | null = null;
let _vaultKey: CryptoKey | null = null;
let _privateKey: CryptoKey | null = null;

export const keyStore = {
  // ---- Session key management (in-memory only) ----

  setAUK(key: CryptoKey): void {
    _auk = key;
  },
  getAUK(): CryptoKey | null {
    return _auk;
  },

  setVaultKey(key: CryptoKey): void {
    _vaultKey = key;
  },
  getVaultKey(): CryptoKey | null {
    return _vaultKey;
  },

  setPrivateKey(key: CryptoKey): void {
    _privateKey = key;
  },
  getPrivateKey(): CryptoKey | null {
    return _privateKey;
  },

  /** Wipe all session keys from memory. Call on logout / tab close. */
  clearAll(): void {
    _auk = null;
    _vaultKey = null;
    _privateKey = null;
  },

  // ---- IndexedDB: encrypted Secret Key for returning users ----

  async storeSecretKey(email: string, secretKey: Uint8Array, password: string, existingOnly = false): Promise<void> {
    const salt = crypto.getRandomValues(new Uint8Array(32))
    const iv = crypto.getRandomValues(new Uint8Array(12))
    const key = await storageKey(password, salt)
    const ciphertext = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, new Uint8Array(secretKey))
    const db = await openDB()
    try {
      const tx = db.transaction(STORE_NAME, 'readwrite')
      const store = tx.objectStore(STORE_NAME)
      const record = { email: email.toLowerCase(), salt, iv, ciphertext }
      if (existingOnly) {
        // A password change or legacy upgrade must respect a concurrent forget.
        const lookup = store.getKey(record.email)
        lookup.onsuccess = () => { if (lookup.result !== undefined) store.put(record) }
      } else {
        store.put(record)
      }
      await txComplete(tx)
    } finally { db.close() }
  },

  async getSecretKey(email: string, password: string): Promise<Uint8Array | null> {
    const db = await openDB()
    try {
      const tx = db.transaction(STORE_NAME, 'readonly')
      const req = tx.objectStore(STORE_NAME).get(email.toLowerCase())
      const record = await new Promise<{
        data?: Uint8Array; salt: Uint8Array<ArrayBuffer>; iv: Uint8Array<ArrayBuffer>; ciphertext: ArrayBuffer
      } | undefined>((resolve, reject) => {
        req.onsuccess = () => resolve(req.result)
        req.onerror = () => reject(req.error)
      })
      if (!record) return null
      // The next successful SRP sign-in rewrites historical raw records.
      if (record.data) return record.data
      const key = await storageKey(password, record.salt)
      try {
        return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: record.iv }, key, record.ciphertext))
      } catch { return null }
    } finally { db.close() }
  },

  async hasSecretKey(email: string): Promise<boolean> {
    const db = await openDB()
    try {
      const req = db.transaction(STORE_NAME).objectStore(STORE_NAME).getKey(email.toLowerCase())
      return await new Promise<boolean>((resolve, reject) => {
        req.onsuccess = () => resolve(req.result !== undefined)
        req.onerror = () => reject(req.error)
      })
    } finally { db.close() }
  },

  /** Remove the encrypted Secret Key for a given email. */
  async deleteSecretKey(email: string): Promise<void> {
    const db = await openDB();
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).delete(email.toLowerCase());
    await txComplete(tx);
    db.close();
  },
};

// ---- Internal helpers ----

async function storageKey(password: string, salt: Uint8Array<ArrayBuffer>): Promise<CryptoKey> {
  const input = await crypto.subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveKey'])
  return crypto.subtle.deriveKey({ name: 'PBKDF2', salt, iterations: 650000, hash: 'SHA-256' },
    input, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
}

function openDB(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'email' });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function txComplete(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}
