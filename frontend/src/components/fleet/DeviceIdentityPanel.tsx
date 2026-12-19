/**
 * DeviceIdentityPanel — the identity TOD pinned for a RouterOS device, and the
 * one place to replace it.
 *
 * The poller pins a router's API certificate (in "auto" TLS mode) and its SSH
 * host key the first time it connects, and afterwards refuses to send
 * credentials to a device that presents a different one. When the certificate
 * changes the device reports as offline with `poll_error_kind:
 * "certificate_changed"`; this panel then shows both fingerprints so the
 * operator can compare them with the router before accepting.
 *
 * The SSH host key has no such signal in the API (a mismatch fails the backup
 * or terminal that hit it), so its action is always available to operators.
 */

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Fingerprint, ShieldAlert } from 'lucide-react'
import { devicesApi, type DeviceIdentityAccept, type DeviceResponse } from '@/lib/api'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { toast } from '@/components/ui/toast'
import { formatDateTime } from '@/lib/utils'

interface DeviceIdentityPanelProps {
  tenantId: string
  device: DeviceResponse
  /** Operators and above may accept; viewers only see the state. */
  canAccept: boolean
}

type Pending = 'certificate' | 'host-key' | null

function FingerprintRow({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] gap-x-2 text-xs">
      <dt className="text-text-muted">{label}</dt>
      <dd className="min-w-0">
        <code className="break-all font-mono text-[11px] text-text-primary">{value}</code>
        {hint && <p className="text-[10px] text-text-muted mt-0.5">{hint}</p>}
      </dd>
    </div>
  )
}

export function DeviceIdentityPanel({ tenantId, device, canAccept }: DeviceIdentityPanelProps) {
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Pending>(null)

  const certificateChanged = device.poll_error_kind === 'certificate_changed'

  const acceptMutation = useMutation({
    mutationFn: (data: DeviceIdentityAccept) =>
      devicesApi.acceptIdentity(tenantId, device.id, data),
    onSuccess: (_result, data) => {
      void queryClient.invalidateQueries({ queryKey: ['device', tenantId, device.id] })
      void queryClient.invalidateQueries({ queryKey: ['device-alerts', tenantId, device.id] })
      toast({
        title: data.tls_certificate
          ? 'New certificate accepted. Polling resumes on the next cycle.'
          : 'SSH host key cleared. The next connection pins the new key.',
      })
      setPending(null)
    },
    onError: (err: { response?: { status?: number; data?: { detail?: string } } }) => {
      const detail = err?.response?.data?.detail
      toast({
        title:
          err?.response?.status === 409 && typeof detail === 'string'
            ? detail
            : 'Could not accept the new identity',
        variant: 'destructive',
      })
      if (err?.response?.status === 409) {
        void queryClient.invalidateQueries({ queryKey: ['device', tenantId, device.id] })
        setPending(null)
      }
    },
  })

  if (!certificateChanged && !device.tls_pin_fingerprint && !device.ssh_host_key_fingerprint) {
    return null
  }

  const confirm = () => {
    if (pending === 'certificate') {
      acceptMutation.mutate({
        tls_certificate: true,
        ssh_host_key: false,
        expected_tls_fingerprint: device.tls_observed_fingerprint ?? null,
      })
    } else if (pending === 'host-key') {
      acceptMutation.mutate({ tls_certificate: false, ssh_host_key: true })
    }
  }

  return (
    <>
      {certificateChanged && (
        <div
          role="alert"
          data-testid="certificate-changed"
          className="rounded-lg border border-error/30 bg-error/5 px-4 py-3 space-y-3"
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-3">
              <ShieldAlert className="h-5 w-5 text-error shrink-0 mt-0.5" />
              <div>
                <p className="text-sm font-medium text-error">
                  Certificate changed: polling is stopped
                </p>
                <p className="text-xs text-text-secondary mt-0.5">
                  This device answered with a different RouterOS API certificate than the one
                  pinned for it
                  {device.tls_cert_changed_at
                    ? ` (first seen ${formatDateTime(device.tls_cert_changed_at)})`
                    : ''}
                  . No login has been sent to it since, and none will be until the new
                  certificate is accepted. If nobody replaced the certificate on the router,
                  something else may be answering on its address.
                </p>
              </div>
            </div>
            {canAccept && (
              <Button
                variant="destructive"
                size="sm"
                className="shrink-0"
                onClick={() => setPending('certificate')}
                data-testid="button-accept-certificate"
              >
                Accept new certificate
              </Button>
            )}
          </div>
          <dl className="space-y-1.5 pl-8">
            {device.tls_observed_cert_fingerprint && (
              <FingerprintRow
                label="Presented certificate"
                value={device.tls_observed_cert_fingerprint}
                hint="SHA-256 of the certificate. Compare with “fingerprint” in /certificate print detail on the router."
              />
            )}
            {device.tls_observed_fingerprint && (
              <FingerprintRow label="Presented public key" value={device.tls_observed_fingerprint} />
            )}
            {device.tls_pin_fingerprint && (
              <FingerprintRow label="Pinned public key" value={device.tls_pin_fingerprint} />
            )}
          </dl>
        </div>
      )}

      {!certificateChanged && (device.tls_pin_fingerprint || device.ssh_host_key_fingerprint) && (
        <div
          data-testid="device-identity"
          className="rounded-sm border border-border-default px-3 py-2 space-y-1.5"
        >
          <div className="flex items-center justify-between gap-2">
            <p className="flex items-center gap-1.5 text-[11px] font-medium text-text-secondary">
              <Fingerprint className="h-3 w-3" />
              Pinned identity
            </p>
            {canAccept && device.ssh_host_key_fingerprint && (
              <Button
                variant="ghost"
                size="sm"
                className="h-6 text-[11px]"
                onClick={() => setPending('host-key')}
                data-testid="button-accept-host-key"
              >
                Accept new host key
              </Button>
            )}
          </div>
          <dl className="space-y-1">
            {device.tls_pin_fingerprint && (
              <FingerprintRow label="API certificate key" value={device.tls_pin_fingerprint} />
            )}
            {device.ssh_host_key_fingerprint && (
              <FingerprintRow label="SSH host key" value={device.ssh_host_key_fingerprint} />
            )}
          </dl>
        </div>
      )}

      <Dialog open={pending !== null} onOpenChange={(open) => !open && setPending(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-error">
              <ShieldAlert className="h-5 w-5" />
              {pending === 'host-key' ? 'Accept a new SSH host key?' : 'Accept the new certificate?'}
            </DialogTitle>
          </DialogHeader>
          {pending === 'certificate' && (
            <div className="space-y-3 text-sm text-text-secondary">
              <p>
                TOD will trust this certificate for <strong>{device.hostname}</strong> from now on
                and send the device&apos;s credentials to whoever holds its key. Only continue if
                the fingerprint below matches the one shown on the router.
              </p>
              <dl className="space-y-1.5">
                {device.tls_observed_cert_fingerprint && (
                  <FingerprintRow
                    label="Certificate"
                    value={device.tls_observed_cert_fingerprint}
                  />
                )}
                {device.tls_observed_fingerprint && (
                  <FingerprintRow label="Public key" value={device.tls_observed_fingerprint} />
                )}
              </dl>
            </div>
          )}
          {pending === 'host-key' && (
            <div className="space-y-3 text-sm text-text-secondary">
              <p>
                TOD will forget the SSH host key pinned for <strong>{device.hostname}</strong> and
                pin whichever key the device presents on the next backup, terminal or
                certificate deployment. Only continue if the host key was regenerated on
                purpose.
              </p>
              {device.ssh_host_key_fingerprint && (
                <dl>
                  <FingerprintRow label="Currently pinned" value={device.ssh_host_key_fingerprint} />
                </dl>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setPending(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={acceptMutation.isPending}
              onClick={confirm}
              data-testid="button-confirm-accept-identity"
            >
              {acceptMutation.isPending
                ? 'Accepting...'
                : pending === 'host-key'
                  ? 'Accept new host key'
                  : 'Accept new certificate'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
