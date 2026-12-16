import { afterEach, expect, it, vi } from 'vitest'
import { getInitialTheme, initializeTheme } from './theme'

afterEach(() => {
  document.documentElement.classList.remove('dark')
  vi.unstubAllGlobals()
})

it('uses the saved appearance before the first render', () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  vi.stubGlobal('localStorage', { getItem: () => JSON.stringify({ state: { theme: 'dark' } }) })
  initializeTheme()
  expect(document.documentElement.classList.contains('dark')).toBe(true)
  expect(getInitialTheme()).toBe('dark')
})

it('uses the system preference when the saved setting is missing or corrupt', () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  vi.stubGlobal('localStorage', { getItem: () => null })
  expect(getInitialTheme()).toBe('light')
  vi.stubGlobal('localStorage', { getItem: () => '{' })
  expect(getInitialTheme()).toBe('light')
})
