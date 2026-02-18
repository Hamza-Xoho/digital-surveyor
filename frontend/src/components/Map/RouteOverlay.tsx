import { Polyline, CircleMarker, Popup } from "react-leaflet"
import type { RoutePlanResult, RouteLeg, RouteConstraint } from "@/hooks/useRoutePlanning"

interface Props {
  result: RoutePlanResult
  selectedLeg: number | null
}

const LEG_COLORS = ["#3b82f6", "#8b5cf6", "#06b6d4", "#10b981"] // blue, violet, cyan, green
const SELECTED_WEIGHT = 6
const DESELECTED_WEIGHT = 3

const SEVERITY_COLORS: Record<string, string> = {
  RED: "#dc2626",
  AMBER: "#f59e0b",
  GREEN: "#16a34a",
}

function getPolylineColor(leg: RouteLeg, legIndex: number): string {
  const rating = leg.overall_rating
  if (rating === "RED") return "#dc2626"
  if (rating === "AMBER") return "#f59e0b"
  return LEG_COLORS[legIndex % LEG_COLORS.length]
}

export default function RouteOverlay({ result, selectedLeg }: Props) {
  if (!result.legs?.length) return null

  return (
    <>
      {result.legs.map((leg) => {
        if (!leg.polyline || leg.polyline.length < 2) return null
        const isSelected = selectedLeg === null || selectedLeg === leg.leg_index
        const positions = leg.polyline.map(([lat, lon]) => [lat, lon] as [number, number])

        return (
          <Polyline
            key={leg.id}
            positions={positions}
            pathOptions={{
              color: getPolylineColor(leg, leg.leg_index),
              weight: isSelected ? SELECTED_WEIGHT : DESELECTED_WEIGHT,
              opacity: isSelected ? 0.85 : 0.35,
              dashArray: isSelected ? undefined : "8 4",
            }}
          />
        )
      })}

      {/* Constraint markers */}
      <ConstraintMarkers result={result} selectedLeg={selectedLeg} />
    </>
  )
}

function ConstraintMarkers({
  result,
  selectedLeg,
}: {
  result: RoutePlanResult
  selectedLeg: number | null
}) {
  const markers: Array<{ constraint: RouteConstraint; leg: RouteLeg; position: [number, number] }> = []

  for (const leg of (result.legs ?? [])) {
    if (selectedLeg !== null && selectedLeg !== leg.leg_index) continue

    for (const c of (leg.constraints ?? [])) {
      if (c.severity === "GREEN") continue

      // Estimate position along the polyline using distance_along_m
      const pos = estimatePosition(leg, c.distance_along_m)
      if (pos) {
        markers.push({ constraint: c, leg, position: pos })
      }
    }
  }

  return (
    <>
      {markers.map(({ constraint: c, leg, position }) => (
        <CircleMarker
          key={c.id}
          center={position}
          radius={8}
          pathOptions={{
            color: SEVERITY_COLORS[c.severity] || "#666",
            fillColor: SEVERITY_COLORS[c.severity] || "#666",
            fillOpacity: 0.8,
            weight: 2,
          }}
        >
          <Popup>
            <div className="text-xs space-y-1">
              <p className="font-semibold capitalize">{c.constraint_type} — {c.severity}</p>
              {c.detail && <p>{c.detail}</p>}
              {c.measured_value != null && (
                <p>Measured: {c.measured_value} | Threshold: {c.threshold_value}</p>
              )}
              <p className="text-muted-foreground">Leg {leg.leg_index + 1}</p>
            </div>
          </Popup>
        </CircleMarker>
      ))}
    </>
  )
}

function estimatePosition(
  leg: RouteLeg,
  distanceAlongM: number | null,
): [number, number] | null {
  if (!leg.polyline || leg.polyline.length === 0) return null

  // If no distance info, use midpoint of the leg
  if (distanceAlongM == null || !leg.distance_m) {
    const mid = Math.floor(leg.polyline.length / 2)
    return leg.polyline[mid] as [number, number]
  }

  // Estimate position as fraction along polyline
  const fraction = Math.min(1, Math.max(0, distanceAlongM / leg.distance_m))
  const idx = Math.min(
    leg.polyline.length - 1,
    Math.floor(fraction * leg.polyline.length),
  )
  return leg.polyline[idx] as [number, number]
}
