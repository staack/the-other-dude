const THEME_STORAGE_KEY = 'tod-ui-state'

export type Theme = 'dark' | 'light'

/**
 * Apply theme class to <html> element.
 * Called both during initialization and on toggle.
 */
export function applyTheme(theme: Theme): void {
  const root = document.documentElement
  if (theme === 'dark') {
    root.classList.add('dark')
  } else {
    root.classList.remove('dark')
  }
}

// Read the same preference before first paint and when constructing the UI store.
export function getInitialTheme(): Theme {
  try {
    const saved = JSON.parse(localStorage.getItem(THEME_STORAGE_KEY) ?? 'null')?.state?.theme
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // A blocked or invalid storage entry should still respect the OS setting.
  }
  return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function initializeTheme(): void {
  applyTheme(getInitialTheme())
}
