import { Clock, Route as RouteIcon, Trash2 } from "lucide-react"
import { Card, CardContent } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { useRouteHistory, useDeleteRoute } from "@/hooks/useRoutePlanning"

interface Props {
  onSelectRoute: (routeId: string) => void
}

const ratingConfig: Record<string, { className: string; label: string }> = {
  GREEN: { className: "bg-green-600", label: "Clear" },
  AMBER: { className: "bg-amber-500", label: "Caution" },
  RED: { className: "bg-red-600", label: "Restricted" },
}

function formatDate(iso: string | null): string {
  if (!iso) return ""
  const d = new Date(iso)
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
}

function formatDistance(m: number | null): string {
  if (!m) return ""
  return `${(m / 1000).toFixed(1)} km`
}

export default function RouteHistory({ onSelectRoute }: Props) {
  const { data: routes, isLoading } = useRouteHistory()
  const deleteMutation = useDeleteRoute()

  if (isLoading) return null
  if (!routes || routes.length === 0) return null

  return (
    <div className="space-y-2">
      <h4 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">
        Recent Routes
      </h4>
      {routes.slice(0, 5).map((route) => {
        const rating = (route.overall_rating || "GREEN") as keyof typeof ratingConfig
        const cfg = ratingConfig[rating] || ratingConfig.GREEN
        const postcodes = route.waypoints
          .filter((wp) => wp.postcode)
          .map((wp) => wp.postcode)
          .join(" → ")

        return (
          <Card
            key={route.id}
            className="cursor-pointer hover:border-foreground/20 transition-all"
            onClick={() => onSelectRoute(route.id)}
            data-testid={`route-history-${route.id}`}
          >
            <CardContent className="p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium truncate">
                    {postcodes || "Route"}
                  </p>
                  <div className="flex items-center gap-3 mt-0.5 text-xs text-muted-foreground">
                    {route.total_distance_m && (
                      <span className="flex items-center gap-1">
                        <RouteIcon className="size-3" />
                        {formatDistance(route.total_distance_m)}
                      </span>
                    )}
                    {route.created_at && (
                      <span className="flex items-center gap-1">
                        <Clock className="size-3" />
                        {formatDate(route.created_at)}
                      </span>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <Badge className={cfg.className}>{cfg.label}</Badge>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-7"
                    onClick={(e) => {
                      e.stopPropagation()
                      deleteMutation.mutate(route.id)
                    }}
                    aria-label="Delete route"
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>
        )
      })}
    </div>
  )
}
