import { Link, useRouterState } from '@tanstack/react-router'
import { Waypoints, BookOpen, AudioLines, Search, PanelLeft } from 'lucide-react'
import { useUIStore } from '@/lib/store'
import { useCommandPalette } from '@/components/command-palette/useCommandPalette'
import { RugLogo } from '@/components/brand/RugLogo'
import { Appearance } from './Appearance'

const modes = [
  ['map', 'Line map', Waypoints],
  ['log', 'Shift log', BookOpen],
  ['scope', 'Scope', AudioLines],
] as const

export function WorkspaceHeader() {
  const location = useRouterState({ select: (s) => s.location })
  const inWorkspace = location.pathname === '/operations'
  const { device, view } = location.search
  const toggle = useUIStore((s) => s.toggleSidebar)
  const openMenu = useUIStore((s) => s.setMobileSidebarOpen)
  const search = useCommandPalette((s) => s.setOpen)
  return (
    <header className="workspace-header">
      <button aria-label="Toggle navigation" onClick={() =>
        window.matchMedia('(min-width: 1024px)').matches ? toggle() : openMenu(true)}>
        <PanelLeft size={19} />
      </button>
      <Link to="/" className="flex items-center gap-2 font-display font-semibold tracking-tight text-lg">
        <RugLogo size={32} />The Other Dude
      </Link>
      {import.meta.env.VITE_PREVIEW_LABEL && (
        <span className="hidden xl:block font-mono text-xs">{import.meta.env.VITE_PREVIEW_LABEL}</span>
      )}
      <nav aria-label="Operations">
        {modes.map(([key, label, Icon]) => (
          <Link key={key} to="/operations" search={{ view: key, device: inWorkspace ? device : undefined }}
            className={inWorkspace && (view ?? 'map') === key ? 'current' : ''}>
            <Icon size={17} />{label}
          </Link>
        ))}
      </nav>
      <button className="ml-auto" aria-label="Search commands" onClick={() => search(true)}>
        <Search size={19} />
      </button>
      <Appearance />
    </header>
  )
}
