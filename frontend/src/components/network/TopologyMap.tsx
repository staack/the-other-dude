/**
 * TopologyMap -- Reactflow-based network topology visualization.
 *
 * Renders managed MikroTik devices as custom nodes with hostname, IP, and
 * status indicators. Edges represent neighbor discovery or shared-subnet
 * connections. Uses dagre for automatic hierarchical layout.
 *
 * Double-click a node to navigate to its device detail page.
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import ReactFlow, {
  Controls,
  MiniMap,
  type Node,
  type Edge,
  type NodeProps,
  type NodeChange,
  Handle,
  Position,
  MarkerType,
} from 'reactflow'
import dagre from '@dagrejs/dagre'
import { Router, Server, Loader2, NetworkIcon, Eye, EyeOff } from 'lucide-react'
import { cn } from '@/lib/utils'
import { networkApi, type TopologyNode, type TopologyEdge } from '@/lib/networkApi'
import 'reactflow/dist/style.css'

// ---------------------------------------------------------------------------
// Dagre layout
// ---------------------------------------------------------------------------

const NODE_WIDTH = 200
// Icon, gap, one hostname line and the status line. Longer names wrap.
const NODE_HEIGHT = 48 + 4 + 20 + 16

function getLayoutedElements(
  nodes: Node[],
  edges: Edge[],
  vertical: boolean,
  heights: ReadonlyMap<string, number>,
): { nodes: Node[]; edges: Edge[] } {
  const g = new dagre.graphlib.Graph()
  g.setDefaultEdgeLabel(() => ({}))
  g.setGraph({ rankdir: vertical ? 'TB' : 'LR', nodesep: vertical ? 12 : 48, ranksep: vertical ? 55 : 110, ranker: 'network-simplex' })

  nodes.forEach((node) => {
    g.setNode(node.id, { width: vertical ? 112 : NODE_WIDTH, height: heights.get(node.id) ?? NODE_HEIGHT })
  })

  edges.forEach((edge) => {
    g.setEdge(edge.source, edge.target)
  })

  dagre.layout(g)

  const layoutedNodes = nodes.map((node) => {
    const nodeWithPosition = g.node(node.id)
    return {
      ...node,
      position: {
        x: nodeWithPosition.x - (vertical ? 112 : NODE_WIDTH) / 2,
        y: nodeWithPosition.y - nodeWithPosition.height / 2,
      },
    }
  })

  return { nodes: layoutedNodes, edges }
}

// ---------------------------------------------------------------------------
// Custom DeviceNode component
// ---------------------------------------------------------------------------

interface DeviceNodeData {
  focused?: boolean
  vertical: boolean
  hostname: string
  ip: string
  status: string
  model: string | null
  uptime: string | null
}

function DeviceNode({ data }: NodeProps<DeviceNodeData>) {
  const DeviceIcon = data.model?.toLowerCase().includes('switch') ? Server : Router
  const state = data.status === 'online' ? 'text-success' : data.status === 'offline' ? 'text-error' : 'text-unknown'
  return (
    <div className={cn('flex flex-col items-center', data.vertical ? 'w-[112px]' : 'w-[200px]')}>
      <Handle type="target" position={data.vertical ? Position.Top : Position.Left}
        className={data.vertical ? '!opacity-0' : '!opacity-0 !top-6 !left-[76px]'} />
      <div className={cn('grid place-items-center rounded-xl border-2 bg-panel h-12 w-12', state,
        data.focused && 'ring-2 ring-accent ring-offset-2 ring-offset-panel')}>
        <DeviceIcon size={26} />
      </div>
      <strong className="w-full text-center text-sm leading-5 mt-1 [overflow-wrap:anywhere]">{data.hostname}</strong>
      <span className={cn('text-xs capitalize', state)}>{data.status}</span>
      <Handle type="source" position={data.vertical ? Position.Bottom : Position.Right}
        className={data.vertical ? '!opacity-0' : '!opacity-0 !top-6 !right-[76px]'} />
    </div>
  )
}

const nodeTypes = { device: DeviceNode }

// ---------------------------------------------------------------------------
// Tooltip (shown on single click / hover)
// ---------------------------------------------------------------------------

interface TooltipData {
  hostname: string
  ip: string
  model: string | null
  status: string
  uptime: string | null
  x: number
  y: number
}

function NodeTooltip({ data }: { data: TooltipData; onClose?: () => void }) {
  return (
    <div
      className="absolute z-50 rounded-lg border border-border bg-elevated px-3 py-2 text-xs pointer-events-none"
      style={{ left: data.x + 10, top: data.y - 10 }}
    >
      <div className="font-medium text-text-primary">{data.hostname}</div>
      <div className="text-text-muted mt-0.5">IP: {data.ip}</div>
      {data.model && <div className="text-text-muted">Model: {data.model}</div>}
      <div className="text-text-muted">
        Status:{' '}
        <span className={data.status === 'online' ? 'text-success' : 'text-error'}>
          {data.status}
        </span>
      </div>
      {data.uptime && <div className="text-text-muted">Uptime: {data.uptime}</div>}
    </div>
  )
}

// ---------------------------------------------------------------------------
// TopologyMap component
// ---------------------------------------------------------------------------

interface TopologyMapProps {
  fleet?: ReadonlyMap<string, string>
  selectedId?: string
  onSelect?: (id: string) => void
  tenantId: string
}

export function TopologyMap({ tenantId, selectedId, onSelect, fleet }: TopologyMapProps) {
  const navigate = useNavigate()
  const [vertical, setVertical] = useState(() => window.matchMedia('(max-width: 660px)').matches)
  useEffect(() => {
    const media = window.matchMedia('(max-width: 660px)')
    const update = () => setVertical(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  const [tooltip, setTooltip] = useState<TooltipData | null>(null)
  const [labels, setLabels] = useState(true)
  const [showSubnetEdges, setShowSubnetEdges] = useState(false)

  const { data: graph, isLoading, error } = useQuery({
    queryKey: ['topology', tenantId],
    queryFn: () => networkApi.getTopology(tenantId),
    enabled: !!tenantId,
    refetchInterval: 5 * 60 * 1000, // Re-fetch every 5 minutes (matches cache TTL)
  })

  // Only show devices from this workspace, even when the cached graph is older.
  const topology = useMemo(() => {
    if (!graph || !fleet) return graph
    return {
      nodes: graph.nodes.filter((n) => fleet.has(n.id)),
      edges: graph.edges.filter((e) => fleet.has(e.source) && fleet.has(e.target)),
    }
  }, [graph, fleet])

  // Count subnet edges for the toggle label
  const subnetEdgeCount = useMemo(
    () => topology?.edges.filter((e: TopologyEdge) => e.label === 'shared subnet').length ?? 0,
    [topology],
  )

  // React Flow measures wrapped labels after layout, including font and width changes.
  const [heights, setHeights] = useState(new Map<string, number>())
  const onNodesChange = useCallback((changes: NodeChange[]) => {
    const measured = changes.filter((change) => change.type === 'dimensions')
    if (!measured.length) return
    setHeights((previous) => {
      let next = previous
      for (const { id, dimensions } of measured) {
        if (!dimensions || dimensions.height === (previous.get(id) ?? NODE_HEIGHT)) continue
        if (next === previous) next = new Map(previous)
        if (dimensions.height === NODE_HEIGHT) next.delete(id)
        else next.set(id, dimensions.height)
      }
      return next
    })
  }, [])

  // Convert backend data to reactflow nodes/edges
  const { nodes, edges } = useMemo(() => {
    if (!topology?.nodes.length) return { nodes: [], edges: [] }

    const rfNodes: Node<DeviceNodeData>[] = topology.nodes.map((n: TopologyNode) => ({
      id: n.id,
      type: 'device',
      data: {
        vertical,
        hostname: n.hostname,
        ip: n.ip,
        status: fleet?.get(n.id) ?? n.status,
        model: n.model,
        uptime: n.uptime,
      },
      position: { x: 0, y: 0 }, // Will be set by dagre
    }))

    // Filter edges: exclude subnet edges when toggle is off
    const visibleEdges = topology.edges.filter(
      (e: TopologyEdge) => showSubnetEdges || e.label !== 'shared subnet',
    )

    const rfEdges: Edge[] = visibleEdges.map((e: TopologyEdge) => {
      const isSubnet = e.label === 'shared subnet'
      const isVpn = e.label === 'vpn tunnel'
      return {
        id: `${e.source}-${e.target}-${e.label}`,
        source: e.source,
        target: e.target,
        label: isSubnet ? undefined : e.label,
        animated: isVpn,
        style: {
          stroke: isVpn ? 'hsl(var(--accent))' : 'hsl(var(--map-link))',
          strokeWidth: isSubnet ? 2 : 3,
          strokeDasharray: isSubnet ? '6 3' : undefined,
          opacity: isSubnet ? 0.4 : 1,
        },
        labelStyle: { fontSize: 12, fill: 'hsl(var(--text-muted))' },
        labelBgStyle: { fill: 'hsl(var(--map-paper))', fillOpacity: 0.9 },
        labelBgPadding: [4, 2] as [number, number],
        markerEnd: isSubnet
          ? undefined
          : { type: MarkerType.ArrowClosed, width: 12, height: 12 },
      }
    })

    return getLayoutedElements(rfNodes, rfEdges, vertical, heights)
  }, [topology, showSubnetEdges, vertical, fleet, heights])

  // Changing selection must not run Dagre again or reset the viewport.
  const displayedNodes = useMemo(() => nodes.map((node) => node.id === selectedId
    ? { ...node, data: { ...node.data, focused: true } } : node), [nodes, selectedId])
  const displayedEdges = useMemo(() => labels ? edges : edges.map((edge) =>
    ({ ...edge, label: undefined })), [edges, labels])

  // Double-click navigates to device detail
  const onNodeDoubleClick = useCallback(
    (_event: React.MouseEvent, node: Node<DeviceNodeData>) => {
      navigate({
        to: '/tenants/$tenantId/devices/$deviceId',
        params: { tenantId, deviceId: node.id },
      })
    },
    [navigate, tenantId],
  )

  // Single-click shows tooltip
  const onNodeClick = useCallback(
    (event: React.MouseEvent, node: Node<DeviceNodeData>) => {
      if (onSelect) return onSelect(node.id)
      const rect = event.currentTarget.closest(".react-flow")?.getBoundingClientRect()
      setTooltip({
        hostname: node.data.hostname,
        ip: node.data.ip,
        model: node.data.model,
        status: node.data.status,
        uptime: node.data.uptime,
        x: event.clientX - (rect?.left ?? 0),
        y: event.clientY - (rect?.top ?? 0),
      })
    },
    [onSelect],
  )

  // Clear tooltip on pane click
  const onPaneClick = useCallback(() => {
    setTooltip(null)
  }, [])

  // Loading state
  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="flex flex-col items-center gap-3">
          <Loader2 className="h-8 w-8 animate-spin text-accent" />
          <span className="text-sm text-text-muted">Loading topology...</span>
        </div>
      </div>
    )
  }

  // Error state
  if (error) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="rounded-lg border border-error/30 bg-error/5 p-6 text-center max-w-sm">
          <p className="text-sm text-error">Failed to load topology</p>
          <p className="text-xs text-text-muted mt-1">
            {error instanceof Error ? error.message : 'Unknown error'}
          </p>
        </div>
      </div>
    )
  }

  // Empty state
  if (!nodes.length) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="flex flex-col items-center gap-3 text-center">
          <NetworkIcon className="h-12 w-12 text-text-muted/40" />
          <div>
            <p className="text-sm text-text-secondary">No devices found</p>
            <p className="text-xs text-text-muted mt-1">
              Add devices to your tenant to see the network topology.
            </p>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className={cn('relative h-full w-full map-paper', vertical && 'pt-11 pb-16')} data-testid="topology-map">
      <ReactFlow
        key={vertical ? 'vertical' : 'horizontal'}
        nodes={displayedNodes}
        edges={displayedEdges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onNodeClick={onNodeClick}
        onNodeDoubleClick={onNodeDoubleClick}
        onPaneClick={onPaneClick}
        nodesConnectable={false}
        nodesDraggable={!onSelect}
        fitViewOptions={{ padding: 0.16, maxZoom: 1.25 }}
        fitView
        minZoom={0.08}
        maxZoom={2}
        proOptions={{ hideAttribution: true }}
      >
        <Controls position="bottom-right" showInteractive={false}
          className="!bg-panel !border-border [&_svg]:fill-current [&>button]:!bg-panel [&>button]:!border-border [&>button]:!text-text-secondary [&>button:hover]:!bg-elevated"
        />
        {!onSelect && !vertical && <MiniMap position="top-left"
          nodeColor={(node) => {
            const data = node.data as DeviceNodeData
            return data.status === 'online'
              ? 'hsl(var(--success))'
              : 'hsl(var(--error))'
          }}
          maskColor="hsl(var(--background) / 0.7)"
          className="!bg-panel !border-border"
        />}
      </ReactFlow>

      {/* Click tooltip */}
      {tooltip && <NodeTooltip data={tooltip} onClose={() => setTooltip(null)} />}

      <button className="absolute right-3 top-3 border rounded-md bg-panel text-xs px-3 py-2"
        onClick={() => setLabels(!labels)} aria-pressed={labels}>{labels ? 'Hide' : 'Show'} link labels</button>
      {/* Legend */}
      <div className="absolute bottom-3 left-3 right-14 w-fit rounded-lg border border-border bg-panel/90 backdrop-blur-sm px-2 py-2 text-xs text-text-muted">
        <div className="flex flex-wrap items-center gap-2 md:gap-4">
          <span className="flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-success" /> Online
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-error" /> Offline
          </span>
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2 border-accent" /> VPN
          </span>
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2" style={{ borderColor: 'hsl(var(--map-link))' }} /> Neighbor
          </span>
          {subnetEdgeCount > 0 && (
            <button
              onClick={() => setShowSubnetEdges((v) => !v)}
              className="flex items-center gap-1.5 hover:text-text-secondary transition-colors"
              title={showSubnetEdges ? 'Hide shared subnet edges' : 'Show shared subnet edges'}
            >
              {showSubnetEdges ? (
                <Eye className="h-3 w-3" />
              ) : (
                <EyeOff className="h-3 w-3" />
              )}
              <span className="w-4 border-t border-dashed border-text-muted" />
              Subnet ({subnetEdgeCount})
            </button>
          )}
          <span className="hidden xl:inline text-text-muted">Double-click to open device</span>
        </div>
      </div>
    </div>
  )
}
