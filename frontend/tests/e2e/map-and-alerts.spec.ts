import { expect, test } from '@playwright/test'

const fleet = ['Gateway', 'Quarry AP', 'Long-device-name-with-descenders-gyp-01'].map(
  (hostname, i) => ({
    id: 'd' + i, hostname, tenant_id: 'lake', tenant_name: 'Lake County',
    model: 'CCR2004', status: i === 1 ? 'offline' : 'online',
    ip_address: '192.0.2.' + (10 + i), last_seen: new Date().toISOString(),
    last_cpu_load: 12, last_memory_used_pct: 26,
  }),
)
const firing = { id: 'event1', device_id: 'd1', tenant_id: 'lake', device_hostname: 'Quarry AP',
  status: 'firing', severity: 'critical', fired_at: new Date().toISOString(),
  message: 'Missed two simulated status checks', rule_name: 'Device unreachable' }

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('tod-ui-state', JSON.stringify({
    version: 0, state: { selectedTenantId: 'lake', uiScale: 100 },
  })))
  await page.route('**/api/**', route => {
    const { pathname: path } = new URL(route.request().url())
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': ready\n\n' })
    const responses: Record<string, unknown> = {
      '/api/auth/me': { id: 'admin', role: 'super_admin', tenant_id: null, email: 'test@example.org' },
      '/api/tenants': [{ id: 'lake', name: 'Lake County' }, { id: 'other', name: 'Other' }],
      '/api/tenants/lake/fleet/summary': fleet,
      '/api/tenants/lake/topology': {
        nodes: fleet.map(d => ({ ...d, ip: d.ip_address })),
        edges: [{ source: 'd0', target: 'd1', label: 'ether1' }, { source: 'd0', target: 'd2', label: 'ether2' }],
      },
      '/api/tenants/lake/alerts': { items: [firing], total: 1, page: 1, per_page: 200 },
      '/api/tenants/lake/alerts/active-count': { count: 1 },
      '/api/tenants/lake/events': [],
      '/api/tenants/lake/fleet/wireless-issues': [],
    }
    return route.fulfill({ json: responses[path] ?? {} })
  })
})

for (const route of ['/topology', '/operations']) {
  test('device names fit their line boxes on ' + route, async ({ page }) => {
    await page.goto(route)
    const labels = page.locator('.react-flow__node-device strong')
    await expect(labels).toHaveCount(fleet.length)
    await page.evaluate(() => document.fonts.ready)
    for (const label of await labels.all()) {
      const fits = await label.evaluate(el => {
        const height = parseFloat(getComputedStyle(el).lineHeight)
        return el.clientHeight >= height && el.scrollHeight <= el.clientHeight &&
          el.scrollWidth <= el.clientWidth
      })
      expect(fits, await label.textContent() ?? 'device name').toBe(true)
    }
  })
}

test('a super admin sees firing alerts for the selected organization', async ({ page }) => {
  const request = page.waitForRequest(req => {
    const url = new URL(req.url())
    return url.pathname === '/api/tenants/lake/alerts' && url.searchParams.get('status') === 'firing'
  })
  await page.goto('/')
  await request
  await expect(page.getByRole('link', { name: /1\s*Critical/i })).toBeVisible()
  await expect(page.getByText('All Clear', { exact: true })).toHaveCount(0)
  await page.goto('/alerts')
  await expect(page.getByText(firing.message)).toBeVisible()
})

test('only a successful empty result can show All Clear', async ({ page }) => {
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/tenants/lake/alerts?*', async route => {
    await pending
    await route.fulfill({ json: { items: [], total: 0 } })
  })
  await page.goto('/')
  await expect(page.getByText('Checking active alerts…')).toBeVisible()
  await expect(page.getByText('All Clear', { exact: true })).toHaveCount(0)
  release()
  await expect(page.getByText('All Clear', { exact: true })).toBeVisible()
})

test('a failed alert request cannot report All Clear', async ({ page }) => {
  await page.route('**/api/tenants/lake/alerts?*', route => route.fulfill({ status: 503, json: {} }))
  await page.goto('/')
  await expect(page.getByText('Unable to load active alerts.')).toBeVisible({ timeout: 14000 })
  await expect(page.getByText('All Clear', { exact: true })).toHaveCount(0)
})

test('severity counts include alerts beyond the first page', async ({ page }) => {
  await page.route('**/api/tenants/lake/alerts?*', route => {
    const severity = new URL(route.request().url()).searchParams.get('severity')
    const total = severity === 'critical' ? 1 : severity === 'warning' ? 200 : severity ? 0 : 201
    return route.fulfill({ json: { items: [{ ...firing, severity: 'warning' }], total } })
  })
  await page.goto('/')
  await expect(page.getByRole('link', { name: /1\s*Critical/i })).toBeVisible()
  await expect(page.getByRole('link', { name: /200\s*Warning/i })).toBeVisible()
})
