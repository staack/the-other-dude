import { type ReactNode, useEffect } from 'react'
import { WorkspaceHeader } from './WorkspaceHeader'
import { Sidebar } from './Sidebar'
import { ShortcutsDialog } from './ShortcutsDialog'
import { CommandPalette } from '@/components/command-palette/CommandPalette'
import { Toaster } from '@/components/ui/toast'
import { useUIStore } from '@/lib/store'
import { LicenseBanner } from '@/components/layout/LicenseBanner'

interface AppLayoutProps {
  children: ReactNode
}

export function AppLayout({ children }: AppLayoutProps) {
  // Apply persisted UI scale on mount
  const uiScale = useUIStore((s) => s.uiScale)
  useEffect(() => {
    document.documentElement.style.zoom = `${uiScale}%`
  }, [uiScale])
  return (
    <div className="flex flex-col overflow-hidden bg-background" style={{ height: (10000 / uiScale) + 'dvh' }}>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:top-4 focus:left-4 focus:z-50 focus:bg-accent focus:text-primary-foreground focus:px-4 focus:py-2 focus:rounded-md focus:text-sm focus:font-medium"
      >
        Skip to main content
      </a>
      <WorkspaceHeader />
      <div className="flex min-h-0 flex-1">
        <Sidebar />
        <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
          <LicenseBanner />
          <main id="main-content" tabIndex={-1} className="flex-1 overflow-auto p-3 md:p-5">
            {children}
          </main>
        </div>
      </div>
      <Toaster />
      <CommandPalette />
      <ShortcutsDialog />
    </div>
  )
}
