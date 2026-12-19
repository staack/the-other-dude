import { useState } from 'react'
import { AlertTriangle, Loader2 } from 'lucide-react'
import { configApi } from '@/lib/api'
import { toast } from '@/components/ui/toast'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog'
import { RestorePreview } from './RestorePreview'

interface RestoreButtonProps {
  tenantId: string
  deviceId: string
  commitSha: string
  backupDate: string
  deviceHostname: string
  open: boolean
  onOpenChange: (open: boolean) => void
  onComplete: () => void
}

type RestorePhase = 'preview' | 'pushing' | 'verifying' | 'done'

/** The reason the API gave (a refusal comes back as 409 with a sentence). */
function failureReason(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  return err instanceof Error ? err.message : 'Restore operation failed'
}

export function RestoreButton({
  tenantId,
  deviceId,
  commitSha,
  backupDate,
  deviceHostname,
  open,
  onOpenChange,
  onComplete,
}: RestoreButtonProps) {
  const [phase, setPhase] = useState<RestorePhase>('preview')
  const [acknowledged, setAcknowledged] = useState(false)

  const handleRestore = async () => {
    setPhase('pushing')

    try {
      const result = await configApi.restore(tenantId, deviceId, commitSha, (stage) => {
        if (stage === 'verifying') setPhase('verifying')
      })
      if (result.status === 'refused') {
        setPhase('preview')
        setAcknowledged(false)
        toast({ title: 'Restore refused', description: result.message, variant: 'destructive' })
        return
      }
      setPhase('done')

      if (result.status === 'committed') {
        toast({
          title: 'Config restored',
          description: result.message,
        })
        onComplete()
        onOpenChange(false)
      } else if (result.status === 'reverted') {
        toast({
          title: 'Restore reverted',
          description: result.message,
          variant: 'destructive',
        })
        onComplete()
        onOpenChange(false)
      } else {
        toast({
          title: 'Restore failed',
          description: result.message,
          variant: 'destructive',
        })
        onOpenChange(false)
      }
    } catch (err: unknown) {
      setAcknowledged(false)
      setPhase('preview')
      const refused =
        (err as { response?: { status?: number } })?.response?.status === 409
      toast({
        title: refused ? 'Restore refused' : 'Restore failed',
        description: failureReason(err),
        variant: 'destructive',
      })
    }
  }

  const isRunning = phase === 'pushing' || phase === 'verifying'

  const handleOpenChange = (nextOpen: boolean) => {
    if (isRunning) return
    if (!nextOpen) {
      setPhase('preview')
      setAcknowledged(false)
    }
    onOpenChange(nextOpen)
  }

  const statusText = () => {
    switch (phase) {
      case 'pushing':
        return 'Saving the current config and preparing the router...'
      case 'verifying':
        return 'The router is rebooting. Waiting for it to come back (this can take a few minutes)...'
      default:
        return null
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-lg max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Restore Config</DialogTitle>
          <DialogDescription>
            This resets{' '}
            <span className="text-text-primary font-medium">{deviceHostname}</span> and
            loads the configuration saved on{' '}
            <span className="text-text-primary font-medium">{backupDate}</span>.
          </DialogDescription>
        </DialogHeader>

        {phase === 'preview' && (
          <>
            <div
              role="alert"
              className="rounded-lg border border-error/40 bg-error/5 px-4 py-3 text-xs text-text-secondary space-y-2"
            >
              <p className="flex items-center gap-2 text-sm font-medium text-error">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                This reboots the router and replaces its whole configuration
              </p>
              <ul className="list-disc pl-5 space-y-1">
                <li>
                  The router is reset and restarts. It is offline for about a minute, and
                  everything behind it loses its connection.
                </li>
                <li>
                  The saved configuration replaces the current one completely. Nothing
                  from the current configuration is merged in.
                </li>
                <li>
                  Users, their passwords and the router&apos;s certificates stay as they
                  are now. Passwords and keys that RouterOS leaves out of an export
                  (Wi-Fi, PPP, IPsec, SNMP and similar) are not restored and must be
                  entered again.
                </li>
                <li>
                  TOD refuses changes to firewall rules or interface lists. An import
                  error triggers a recovery attempt and another reboot. Keep independent
                  console access available in case the router cannot reconnect.
                </li>
              </ul>
              <label className="flex items-start gap-2 pt-1 text-text-primary cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={acknowledged}
                  onChange={(e) => setAcknowledged(e.target.checked)}
                />
                <span>
                  I understand that {deviceHostname} will reboot and its configuration
                  will be replaced.
                </span>
              </label>
            </div>
            <RestorePreview
              tenantId={tenantId}
              deviceId={deviceId}
              commitSha={commitSha}
              onProceed={() => void handleRestore()}
              onCancel={() => handleOpenChange(false)}
              isProceedDisabled={!acknowledged}
            />
          </>
        )}

        {isRunning && (
          <div className="flex items-center gap-3 rounded-lg border border-warning/40 bg-warning/10 px-4 py-3 text-sm text-warning">
            <Loader2 className="h-4 w-4 animate-spin flex-shrink-0" />
            <span role="status">{statusText()}</span>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
