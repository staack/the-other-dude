import { useState } from 'react'
import { devicesApi } from '@/lib/api'
import { parsePreview, inventoryConflicts, type Candidate } from './dude'

export function DudeReview({
  tenant,
  onSelect,
  disabled,
}: {
  tenant: string
  onSelect: (rows: Candidate[] | null) => void
  disabled: boolean
}) {
  const [rows, setRows] = useState<Candidate[]>([])
  const [blocked, setBlocked] = useState(new Set<string>())
  const [selected, setSelected] = useState(new Set<string>())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function load(file: File) {
    setBusy(true)
    setError('')
    onSelect([])
    try {
      if (file.size > 1024 * 1024) throw new Error()
      const batch = parsePreview(await file.text(), tenant)
      const existing: Candidate[] = []
      for (let page = 1; ; page++) {
        const result = await devicesApi.list(tenant, { page, page_size: 100, sort_by: 'hostname' })
        existing.push(...result.items)
        if (existing.length >= result.total) break
        if (!result.items.length) throw new Error()
      }
      setBlocked(inventoryConflicts(batch, existing))
      setRows(batch)
    } catch {
      setError(
        'Could not verify this preview. Check the organization, file format and inventory access.',
      )
      onSelect(null)
    } finally {
      setBusy(false)
    }
  }
  function choose(next: Set<string>) {
    setSelected(next)
    onSelect(rows.filter((d) => next.has(d.ip_address)))
  }
  return (
    <fieldset
      disabled={disabled || busy}
      className="col-span-2 rounded-md border border-border p-3 space-y-2 text-xs"
    >
      <legend>The Dude import</legend>
      {rows.length === 0 ? (
        <label>
          Open a JSON preview from <code>tod preview</code> for {tenant}
          <input
            className="block mt-2 max-w-full"
            type="file"
            accept=".json"
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) void load(file)
            }}
          />
        </label>
      ) : (
        <>
          <p>
            {selected.size} selected · {blocked.size} existing names or addresses excluded
          </p>
          <p>
            Verify every target before adding. TOD will use the chosen profile to contact devices.
            Some devices may succeed even if others fail.
          </p>
          <div className="flex gap-4 text-accent">
            <button
              type="button"
              onClick={() =>
                choose(new Set(rows.map((d) => d.ip_address).filter((ip) => !blocked.has(ip))))
              }
            >
              Select eligible
            </button>
            <button type="button" onClick={() => choose(new Set())}>
              Clear selection
            </button>
            <button
              type="button"
              onClick={() => {
                setRows([])
                setSelected(new Set())
                onSelect(null)
              }}
            >
              Remove preview
            </button>
          </div>
          <div className="max-h-48 overflow-auto">
            {rows.map((row) => (
              <label key={row.ip_address} className="flex items-center gap-2 p-1">
                <input
                  type="checkbox"
                  disabled={blocked.has(row.ip_address)}
                  checked={selected.has(row.ip_address)}
                  onChange={(e) => {
                    const next = new Set(selected)
                    if (e.target.checked) next.add(row.ip_address)
                    else next.delete(row.ip_address)
                    choose(next)
                  }}
                />
                <span className="font-mono">{row.ip_address}</span>
                <span className="break-all">{row.hostname}</span>
                {blocked.has(row.ip_address) && ' · Conflict'}
              </label>
            ))}
          </div>
        </>
      )}
      {busy && <p role="status">Checking inventory…</p>}
      {error && <p role="alert">{error}</p>}
    </fieldset>
  )
}
