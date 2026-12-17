import { createFileRoute } from '@tanstack/react-router'
import { SystemHealth } from '@/components/system-health/SystemHealth'

export const Route = createFileRoute('/_authenticated/system-health')({
  component: SystemHealth,
})
