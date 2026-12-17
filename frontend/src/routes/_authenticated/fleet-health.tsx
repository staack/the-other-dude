import { createFileRoute } from '@tanstack/react-router'
import { FleetHealth } from '@/components/operations/FleetHealth'

export const Route = createFileRoute('/_authenticated/fleet-health')({ component: FleetHealth })
