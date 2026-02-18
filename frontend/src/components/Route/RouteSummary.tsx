import { Clock, Route as RouteIcon, AlertTriangle, CheckCircle, XCircle } from "lucide-react"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import type { RoutePlanResult, RouteLeg, RouteConstraint } from "@/hooks/useRoutePlanning"

interface Props {
  result: RoutePlanResult
  selectedLeg: number | null
  onLegSelect: (legIndex: number | null) => void
}

const ratingConfig = {
  GREEN: { className: "bg-green-600 hover:bg-green-700", label: "Clear", icon: CheckCircle },
  AMBER: { className: "bg-amber-500 hover:bg-amber-600", label: "Caution", icon: AlertTriangle },
  RED: { className: "bg-red-600 hover:bg-red-700", label: "Restricted", icon: XCircle },
}

function formatDistance(m: number | null): string {
  if (!m) return "—"
  if (m >= 1000) return `${(m / 1000).toFixed(1)} km`
  return `${Math.round(m)} m`
}

function formatDuration(s: number | null): string {
  if (!s) return "—"
  const mins = Math.round(s / 60)
  if (mins >= 60) {
    const h = Math.floor(mins / 60)
    const m = mins % 60
    return `${h}h ${m}m`
  }
  return `${mins} min`
}

function ConstraintSummary({ constraints }: { constraints: RouteConstraint[] }) {
  const red = constraints.filter((c) => c.severity === "RED").length
  const amber = constraints.filter((c) => c.severity === "AMBER").length

  if (red === 0 && amber === 0) {
    return <span className="text-xs text-green-600">No issues found</span>
  }

  return (
    <div className="flex gap-1.5">
      {red > 0 && (
        <Badge variant="destructive" className="text-xs px-1.5 py-0">
          {red} RED
        </Badge>
      )}
      {amber > 0 && (
        <Badge className="bg-amber-500 text-xs px-1.5 py-0">
          {amber} AMBER
        </Badge>
      )}
    </div>
  )
}

function LegCard({
  leg,
  isSelected,
  onSelect,
}: {
  leg: RouteLeg
  isSelected: boolean
  onSelect: () => void
}) {
  const rating = (leg.overall_rating || "GREEN") as keyof typeof ratingConfig
  const config = ratingConfig[rating] || ratingConfig.GREEN

  return (
    <Card
      className={`cursor-pointer transition-all ${isSelected ? "ring-2 ring-primary" : "hover:border-foreground/20"}`}
      onClick={onSelect}
      data-testid={`route-leg-${leg.leg_index}`}
    >
      <CardContent className="p-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">
                Leg {leg.leg_index + 1}
              </span>
              <Badge className={`${config.className} text-xs`}>
                {config.label}
              </Badge>
            </div>
            <p className="text-sm font-medium mt-1 truncate">
              {leg.origin_label || leg.origin_postcode || "Origin"} → {leg.dest_label || leg.dest_postcode || "Destination"}
            </p>
            <div className="flex items-center gap-3 mt-1 text-xs text-muted-foreground">
              <span className="flex items-center gap-1">
                <RouteIcon className="size-3" />
                {formatDistance(leg.distance_m)}
              </span>
              <span className="flex items-center gap-1">
                <Clock className="size-3" />
                {formatDuration(leg.duration_s)}
              </span>
            </div>
          </div>
        </div>

        {(leg.constraints?.length ?? 0) > 0 && (
          <div className="mt-2 pt-2 border-t">
            <ConstraintSummary constraints={leg.constraints} />
          </div>
        )}
      </CardContent>
    </Card>
  )
}

export default function RouteSummary({ result, selectedLeg, onLegSelect }: Props) {
  const rating = (result.overall_rating || "GREEN") as keyof typeof ratingConfig
  const config = ratingConfig[rating] || ratingConfig.GREEN
  const RatingIcon = config.icon

  return (
    <div className="space-y-3">
      {/* Overall summary */}
      <Card>
        <CardContent className="pt-4">
          <div className="flex items-center justify-between">
            <div>
              <div className="flex items-center gap-2">
                <p className="text-sm font-semibold">{result.vehicle_class}</p>
                <Badge className={config.className}>
                  <RatingIcon className="size-3 mr-1" />
                  {config.label}
                </Badge>
              </div>
              <div className="flex items-center gap-3 mt-1 text-xs text-muted-foreground">
                <span>{formatDistance(result.total_distance_m)}</span>
                <span>{formatDuration(result.total_duration_s)}</span>
                <span>{(result.legs?.length ?? 0)} legs</span>
              </div>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Leg breakdown */}
      <div className="space-y-2">
        <h4 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">
          Route Legs
        </h4>
        {(result.legs ?? []).map((leg) => (
          <LegCard
            key={leg.id}
            leg={leg}
            isSelected={selectedLeg === leg.leg_index}
            onSelect={() =>
              onLegSelect(selectedLeg === leg.leg_index ? null : leg.leg_index)
            }
          />
        ))}
      </div>

      {/* Constraint details for selected leg */}
      {selectedLeg !== null && (
        <ConstraintDetails
          leg={result.legs.find((l) => l.leg_index === selectedLeg)!}
        />
      )}
    </div>
  )
}

function ConstraintDetails({ leg }: { leg: RouteLeg }) {
  if (!leg.constraints?.length) {
    return (
      <Card>
        <CardContent className="py-3">
          <p className="text-sm text-muted-foreground text-center">
            No constraints found on this leg.
          </p>
        </CardContent>
      </Card>
    )
  }

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">
          Constraints — Leg {leg.leg_index + 1}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="space-y-2">
          {(leg.constraints ?? []).map((c) => {
            const rating = c.severity as keyof typeof ratingConfig
            const cfg = ratingConfig[rating] || ratingConfig.GREEN
            return (
              <div
                key={c.id}
                className="flex items-start gap-2 p-2 rounded border text-sm"
              >
                <Badge className={`${cfg.className} text-xs shrink-0 mt-0.5`}>
                  {c.severity}
                </Badge>
                <div className="min-w-0">
                  <p className="font-medium capitalize">
                    {c.constraint_type}
                  </p>
                  {c.detail && (
                    <p className="text-xs text-muted-foreground mt-0.5">
                      {c.detail}
                    </p>
                  )}
                  {c.measured_value != null && c.threshold_value != null && (
                    <p className="text-xs text-muted-foreground">
                      Measured: {c.measured_value} | Threshold: {c.threshold_value}
                    </p>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </CardContent>
    </Card>
  )
}
