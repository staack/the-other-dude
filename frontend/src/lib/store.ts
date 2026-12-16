import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { applyTheme, getInitialTheme } from './theme'

type UIScale = 100 | 110 | 125

interface UIState {
  selectedTenantId: string | null
  sidebarCollapsed: boolean
  mobileSidebarOpen: boolean
  theme: 'dark' | 'light'
  uiScale: UIScale

  setSelectedTenantId: (id: string | null) => void
  setSidebarCollapsed: (collapsed: boolean) => void
  toggleSidebar: () => void
  setMobileSidebarOpen: (open: boolean) => void
  setTheme: (theme: 'dark' | 'light') => void
  setUIScale: (scale: UIScale) => void
}

export const useUIStore = create<UIState>()(
  persist(
    (set) => ({
      selectedTenantId: null,
      sidebarCollapsed: false,
      mobileSidebarOpen: false,
      theme: getInitialTheme(),
      uiScale: 100,

      setSelectedTenantId: (id) => set({ selectedTenantId: id }),
      setSidebarCollapsed: (collapsed) => set({ sidebarCollapsed: collapsed }),
      toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
      setMobileSidebarOpen: (open) => set({ mobileSidebarOpen: open }),
      setTheme: (theme) => {
        applyTheme(theme)
        set({ theme })
      },
      setUIScale: (scale) => {
        document.documentElement.style.zoom = `${scale}%`
        set({ uiScale: scale })
      },
    }),
    {
      name: 'tod-ui-state',
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        theme: state.theme,
        selectedTenantId: state.selectedTenantId,
        uiScale: state.uiScale,
      }),
    },
  ),
)
