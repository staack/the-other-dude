import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@/test/test-utils'
import { ConfigTab } from '@/components/config/ConfigTab'

const loadViewer = vi.hoisted(() => vi.fn())

vi.mock('@/lib/api', () => ({
  configApi: {
    listBackups: async () => [
      { id: 'a', commit_sha: 'aaaaaaa', created_at: '2026-01-01', trigger_type: 'manual', encryption_tier: null },
      { id: 'b', commit_sha: 'bbbbbbb', created_at: '2026-01-02', trigger_type: 'manual', encryption_tier: 2 },
    ],
  },
}))

vi.mock('@/components/config/ConfigDiffViewer', () => {
  loadViewer()
  return {
    ConfigDiffViewer: (props: Record<string, unknown>) => <pre data-testid="diff">{JSON.stringify(props)}</pre>,
  }
})

it('loads the viewer only on compare and preserves selection order and encryption metadata', async () => {
  render(<ConfigTab tenantId="tenant" deviceId="device" deviceHostname="router" />)
  fireEvent.click(await screen.findByText('bbbbbbb'))
  fireEvent.click(screen.getByText('aaaaaaa'))
  expect(loadViewer).not.toHaveBeenCalled()

  fireEvent.click(screen.getByRole('button', { name: 'Compare selected' }))
  const viewer = await screen.findByTestId('diff')
  expect(loadViewer).toHaveBeenCalledOnce()
  expect(JSON.parse(viewer.textContent!)).toEqual({
    tenantId: 'tenant', deviceId: 'device', oldSha: 'bbbbbbb', newSha: 'aaaaaaa',
    oldDate: '2026-01-02', newDate: '2026-01-01', isEncrypted: true,
  })
  fireEvent.click(screen.getByText('aaaaaaa'))
  expect(screen.queryByTestId('diff')).toBeNull()
})
