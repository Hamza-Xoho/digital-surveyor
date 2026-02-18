import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { OpenAPI } from "@/client/core/OpenAPI"
import { getAccessToken } from "@/utils/token"

// --- Types ---

export interface RouteConstraint {
  id: string
  constraint_type: string
  severity: "GREEN" | "AMBER" | "RED"
  vehicle_class: string | null
  distance_along_m: number | null
  measured_value: number | null
  threshold_value: number | null
  detail: string | null
}

export interface RouteLeg {
  id: string
  leg_index: number
  origin_lat: number
  origin_lon: number
  origin_postcode: string | null
  origin_label: string | null
  dest_lat: number
  dest_lon: number
  dest_postcode: string | null
  dest_label: string | null
  distance_m: number | null
  duration_s: number | null
  overall_rating: string | null
  polyline: [number, number][] // [[lat, lon], ...]
  constraints: RouteConstraint[]
}

export interface RoutePlanResult {
  id: string
  waypoints: Array<{
    lat: number
    lon: number
    label: string
    postcode: string | null
  }>
  legs: RouteLeg[]
  total_distance_m: number | null
  total_duration_s: number | null
  overall_rating: string | null
  vehicle_class: string
  created_at: string | null
}

export interface RouteListItem {
  id: string
  waypoints: Array<{
    lat: number
    lon: number
    label: string
    postcode: string | null
  }>
  total_distance_m: number | null
  total_duration_s: number | null
  overall_rating: string | null
  notes: string | null
  created_at: string | null
}

interface PlanRouteParams {
  pickup_postcode: string
  destination_postcode: string
  vehicle_classes?: string[]
}

// --- API calls ---

async function planRoute(params: PlanRouteParams): Promise<RoutePlanResult[]> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required to plan routes")

  const res = await fetch(`${OpenAPI.BASE}/api/v1/routes/plan`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(params),
  })

  if (!res.ok) {
    let detail = "Route planning failed"
    try {
      const err = await res.json()
      detail = err.detail || detail
    } catch {
      detail = `Route planning failed (${res.status})`
    }
    throw new Error(detail)
  }

  return res.json()
}

async function fetchRoutes(): Promise<RouteListItem[]> {
  const token = getAccessToken()
  if (!token) return []

  const res = await fetch(`${OpenAPI.BASE}/api/v1/routes/`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    if (res.status === 401) return []
    throw new Error("Failed to fetch routes")
  }
  const json = await res.json()
  return json.data ?? []
}

async function fetchRouteDetail(routeId: string): Promise<RoutePlanResult | null> {
  const token = getAccessToken()
  if (!token) return null

  const res = await fetch(`${OpenAPI.BASE}/api/v1/routes/${routeId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) return null
  return res.json()
}

async function deleteRoute(routeId: string): Promise<void> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required")

  const res = await fetch(`${OpenAPI.BASE}/api/v1/routes/${routeId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) throw new Error("Failed to delete route")
}

// --- Hooks ---

export function usePlanRoute() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: planRoute,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["routes"] })
    },
  })
}

export function useRouteHistory() {
  return useQuery<RouteListItem[]>({
    queryKey: ["routes"],
    queryFn: fetchRoutes,
  })
}

export function useRouteDetail(routeId: string | null) {
  return useQuery<RoutePlanResult | null>({
    queryKey: ["routes", routeId],
    queryFn: () => (routeId ? fetchRouteDetail(routeId) : null),
    enabled: !!routeId,
  })
}

export function useDeleteRoute() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: deleteRoute,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["routes"] })
    },
  })
}
