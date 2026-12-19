/**
 * RollbackAlert — Banner offering a rollback after a recent config push.
 *
 * A rollback has the router load the binary backup The Other Dude saved on it
 * before the push (`/system backup load`). That reboots the router, so the
 * banner asks for confirmation and says so first. The command is sent over
 * SSH, so the button is only offered while the device is reachable; while it
 * is not, the banner explains how to recover on site.
 *
 * The request can come back with a result other than "committed" (the router
 * did not return, or its API does not answer), and with 409 when the backup
 * is no longer on the router. Both are shown as failures with the reason.
 */

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, RotateCcw } from 'lucide-react'
import { configApi } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { toast } from '@/components/ui/toast'

interface RollbackAlertProps {
  tenantId: string
  deviceId: string
  deviceStatus: string
  /** Whether there's a recent push alert for this device */
  hasRecentPushAlert: boolean
}

function failureReason(err: unknown): string | undefined {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : undefined
}

export function RollbackAlert({
  tenantId,
  deviceId,
  deviceStatus,
  hasRecentPushAlert,
}: RollbackAlertProps) {
  const queryClient = useQueryClient()
  const [confirming, setConfirming] = useState(false)

  const rollbackMutation = useMutation({
    mutationFn: () => configApi.emergencyRollback(tenantId, deviceId),
    onSuccess: (result) => {
      if (result.status === 'committed') {
        toast({ title: 'Rollback successful', description: result.message })
      } else {
        toast({ title: 'Rollback failed', description: result.message, variant: 'destructive' })
      }
      void queryClient.invalidateQueries({ queryKey: ['config-backups', tenantId, deviceId] })
    },
    onError: (err) => {
      toast({ title: 'Rollback failed', description: failureReason(err), variant: 'destructive' })
    },
    onSettled: () => setConfirming(false),
  })

  if (!hasRecentPushAlert) {
    return null
  }

  const isOffline = deviceStatus === 'offline'

  return (
    <div className="rounded-lg border border-warning/30 bg-warning/5 px-4 py-3 flex items-center justify-between gap-4">
      <div className="flex items-center gap-3">
        <AlertTriangle className="h-5 w-5 text-warning shrink-0" />
        <div>
          <p className="text-sm font-medium text-warning">
            {isOffline
              ? 'Device went offline after a config change'
              : 'Config was changed recently'}
          </p>
          <p className="text-xs text-text-secondary mt-0.5">
            {isOffline
              ? 'Rollback is sent over SSH, so it needs the device to be reachable. ' +
                'While it is offline, recover it on site: a backup named portal-pre-push-… ' +
                'was saved on the device before the change and can be loaded with ' +
                '/system backup load.'
              : confirming
                ? 'Rolling back reboots the router. It loads the backup saved on it before ' +
                  'that change, is offline for about a minute, and everything changed ' +
                  'since then is replaced.'
                : 'You can roll back to the config saved before that change. ' +
                  'This reboots the router.'}
          </p>
        </div>
      </div>
      {!isOffline && !confirming && (
        <Button variant="destructive" size="sm" onClick={() => setConfirming(true)}>
          <RotateCcw className="h-4 w-4 mr-1.5" />
          Rollback Now
        </Button>
      )}
      {!isOffline && confirming && (
        <div className="flex items-center gap-2 shrink-0">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setConfirming(false)}
            disabled={rollbackMutation.isPending}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            size="sm"
            onClick={() => rollbackMutation.mutate()}
            disabled={rollbackMutation.isPending}
          >
            <RotateCcw className="h-4 w-4 mr-1.5" />
            {rollbackMutation.isPending ? 'Rolling back, router rebooting...' : 'Reboot and roll back'}
          </Button>
        </div>
      )}
    </div>
  )
}
