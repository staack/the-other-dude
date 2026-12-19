import { useMemo } from 'react'
import { useAuth } from '@/lib/auth'
import { createRootRoute, Outlet } from '@tanstack/react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NotFoundPage } from '@/components/ui/error-boundary'

const createClient = () => new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: 1,
    },
  },
})

function RootComponent() {
  const principal = useAuth(({ user }) =>
    user ? JSON.stringify([user.id, user.tenant_id, user.role]) : 'anonymous',
  )
  // A new principal gets a fresh cache; principal is the only input that matters.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const queryClient = useMemo(() => createClient(), [principal])
  return (
    <QueryClientProvider key={principal} client={queryClient}>
      <Outlet />
    </QueryClientProvider>
  )
}

export const Route = createRootRoute({
  component: RootComponent,
  notFoundComponent: NotFoundPage,
})
