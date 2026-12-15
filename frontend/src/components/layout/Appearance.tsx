import { Sun, Moon } from 'lucide-react'
import { useUIStore } from '@/lib/store'

export function Appearance() {
  const theme = useUIStore((s) => s.theme)
  const setTheme = useUIStore((s) => s.setTheme)
  return (
    <div className="appearance" role="group" aria-label="Appearance">
      {([['light', 'Beacon', Sun], ['dark', 'Sonar', Moon]] as const).map(([mode, name, Icon]) => (
        <button key={mode} type="button" aria-pressed={theme === mode}
          onClick={() => setTheme(mode)} aria-label={name + ' · ' + mode} title={name + ' · ' + mode}>
          <Icon size={16} /><span>{name}</span>
        </button>
      ))}
    </div>
  )
}
