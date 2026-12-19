import { useCallback, useEffect, useMemo } from 'react'
import { createFileRoute, Outlet, Navigate, redirect, useNavigate, useRouterState } from '@tanstack/react-router'
import { useQueryClient } from '@tanstack/react-query'
import { AnimatePresence } from 'framer-motion'
// toast import removed — alert toasts were noisy at fleet scale
import { useAuth } from '@/lib/auth'
import { useUIStore } from '@/lib/store'
import { useEventStream, type SSEEvent } from '@/hooks/useEventStream'
import { usePageTitle } from '@/hooks/usePageTitle'
import { useSequenceShortcut } from '@/hooks/useShortcut'
import { EventStreamProvider } from '@/contexts/EventStreamContext'
import type { FleetDevice } from '@/lib/api'
import { AppLayout } from '@/components/layout/AppLayout'
import { PageTransition } from '@/components/layout/PageTransition'
import { LoadingText } from '@/components/ui/skeleton'
import { ErrorBoundary } from '@/components/ui/error-boundary'

export const Route = createFileRoute('/_authenticated')({
  beforeLoad: () => {
    const { isAuthenticated } = useAuth.getState()
    if (!isAuthenticated) {
      throw redirect({ to: '/login' })
    }
  },
  component: AuthenticatedLayout,
})

function AuthenticatedLayout() {
  const { isAuthenticated, isLoading, user } = useAuth()
  const routerState = useRouterState()
  const pageKey = routerState.location.pathname
  const queryClient = useQueryClient()
  const nav = useNavigate()

  usePageTitle()

  const isSuperAdmin = user?.role === 'super_admin'
  const selectedTenantId = useUIStore((s) => s.selectedTenantId)

  // For regular users, use their tenant_id. For super_admin, use selectedTenantId.
  const effectiveTenantId = isSuperAdmin ? selectedTenantId : (user?.tenant_id ?? null)

  // Coalesce telemetry only. Alerts and job events still run immediately.
  const fleet = useMemo(() => {
    const key = ['fleet-summary', isSuperAdmin ? 'all' : (effectiveTenantId ?? '')]
    const pending = new Map<string, { status: string; last_seen: string }>()
    // Mutable batch state lives in one object so callbacks never reassign
    // variables captured at render time.
    const st: {
      timer: ReturnType<typeof setTimeout> | undefined
      metrics: boolean
      refreshing: boolean
      dirty: boolean
    } = { timer: undefined, metrics: false, refreshing: false, dirty: false }

    function schedule() {
      if (st.timer === undefined) st.timer = setTimeout(flush, 1000)
    }

    function flush() {
      st.timer = undefined
      if (pending.size) {
        const updates = new Map(pending)
        pending.clear()
        queryClient.setQueryData<FleetDevice[]>(key, (old) =>
          old?.map((device) => {
            const patch = updates.get(device.id)
            return patch ? { ...device, ...patch } : device
          }),
        )
        void queryClient.invalidateQueries({
          predicate: ({ queryKey: k }) =>
            k[0] === 'device' && updates.has(String(k.length > 2 ? k[2] : k[1])),
        })
      }

      // Keep a trailing refresh for events received while the last one ran.
      if (st.refreshing || !st.dirty) return
      st.refreshing = true
      st.dirty = false
      const keys = st.metrics ? ['fleet-summary', 'fleet-devices'] : ['fleet-devices']
      st.metrics = false
      void Promise.all(keys.map((name) => queryClient.invalidateQueries({ queryKey: [name] })))
        .finally(() => {
          st.refreshing = false
          if (st.dirty) schedule()
        })
    }

    return {
      enqueue(update?: { device_id: string; status: string }) {
        if (update) {
          pending.set(update.device_id, { status: update.status, last_seen: new Date().toISOString() })
        } else {
          st.metrics = true
        }
        st.dirty = true
        schedule()
      },
      cancel() {
        clearTimeout(st.timer)
        st.timer = undefined
        pending.clear()
        st.metrics = false
        st.dirty = false
      },
    }
  }, [queryClient, effectiveTenantId, isSuperAdmin, user?.id])

  useEffect(() => () => fleet.cancel(), [fleet])

  const onEvent = useCallback(
    (event: SSEEvent) => {
      switch (event.type) {
        // ── Device status changes (RT-02) ─────────────────────────────────
        case 'device_status': {
          fleet.enqueue(event.data as { device_id: string; status: string })
          break
        }

        // ── Alert fired (RT-03) ───────────────────────────────────────────
        case 'alert_fired':
        case 'alert_resolved': {
          // The dashboard, Active tab and sidebar use separate caches.
          void queryClient.invalidateQueries({ queryKey: ['alerts'] })
          void queryClient.invalidateQueries({ queryKey: ['alert-active-count'] })
          void queryClient.invalidateQueries({ queryKey: ['dashboard-events'] })
          void queryClient.invalidateQueries({ queryKey: ['active-alerts'] })
          void queryClient.invalidateQueries({ queryKey: ['alert-events'] })
          void queryClient.invalidateQueries({ queryKey: ['dashboard-alerts'] })
          break
        }

        // ── Config push progress (RT-04) ──────────────────────────────────
        case 'config_push': {
          const { device_id, stage, message } = event.data as {
            device_id: string
            stage: string
            message?: string
          }
          window.dispatchEvent(
            new CustomEvent('config-push-progress', {
              detail: { device_id, stage, message },
            }),
          )
          // On terminal states, invalidate config backup queries
          if (['committed', 'reverted', 'failed'].includes(stage)) {
            void queryClient.invalidateQueries({
              queryKey: ['config-backups', device_id],
            })
          }
          break
        }

        // ── Firmware upgrade progress (RT-05) ─────────────────────────────
        case 'firmware_progress': {
          const { job_id, device_id, stage, message, target_version } = event.data as {
            job_id?: string
            device_id?: string
            stage: string
            message?: string
            target_version?: string
          }
          window.dispatchEvent(
            new CustomEvent('firmware-progress', {
              detail: { job_id, device_id, stage, message, target_version },
            }),
          )
          // Invalidate firmware job queries so polling-based components also update
          if (job_id) {
            void queryClient.invalidateQueries({
              queryKey: ['upgrade-job'],
            })
          }
          if (['completed', 'failed'].includes(stage)) {
            void queryClient.invalidateQueries({ queryKey: ['firmware-overview'] })
            void queryClient.invalidateQueries({ queryKey: ['upgrade-jobs'] })
          }
          break
        }

        // ── Metric updates ────────────────────────────────────────────────
        case 'metric_update': {
          fleet.enqueue()
          break
        }
      }
    },
    [queryClient, fleet],
  )

  // Only connect SSE when authenticated and we have a tenant context
  const sseEnabled = isAuthenticated && !isLoading
  const { connectionState, lastConnectedAt, reconnect } = useEventStream(
    sseEnabled ? effectiveTenantId : null,
    onEvent,
  )

  // ── Global navigation shortcuts (g + key) ──────────────────────────────────
  const shortcutsEnabled = isAuthenticated && !isLoading
  useSequenceShortcut(['g', 'd'], () => void nav({ to: '/' }), shortcutsEnabled)
  useSequenceShortcut(['g', 'a'], () => void nav({ to: '/alerts' }), shortcutsEnabled)
  useSequenceShortcut(['g', 't'], () => void nav({ to: '/topology' }), shortcutsEnabled)
  useSequenceShortcut(['g', 'f'], () => void nav({ to: '/firmware' }), shortcutsEnabled)

  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-background">
        <LoadingText />
      </div>
    )
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" />
  }

  // Hide sidebar/header during setup wizard for a focused experience
  const isSetup = pageKey === '/setup'

  return (
    <EventStreamProvider
      connectionState={connectionState}
      lastConnectedAt={lastConnectedAt}
      reconnect={reconnect}
    >
      <ErrorBoundary>
        {isSetup ? (
          <Outlet />
        ) : (
          <AppLayout data-app-scope="fleet">
            <AnimatePresence mode="wait">
              <PageTransition pageKey={pageKey}>
                <Outlet />
              </PageTransition>
            </AnimatePresence>
          </AppLayout>
        )}
      </ErrorBoundary>
    </EventStreamProvider>
  )
}
