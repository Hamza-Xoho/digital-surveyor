import { CircleMarker, Popup } from "react-leaflet"
import type { HeatmapPoint } from "@/hooks/useJobs"

interface Props {
  points: HeatmapPoint[]
  maxWeight?: number
}

const SEVERITY_GRADIENT: Record<string, string> = {
  RED: "#dc2626",
  AMBER: "#f59e0b",
  GREEN: "#22c55e",
}

export default function HeatmapOverlay({ points, maxWeight }: Props) {
  if (!points || points.length === 0) return null

  const max = maxWeight ?? Math.max(...points.map((p) => p.weight), 1)

  return (
    <>
      {points.map((point, i) => {
        const intensity = Math.min(1, point.weight / max)
        const radius = 6 + intensity * 18
        const opacity = 0.3 + intensity * 0.5
        const color =
          (point.severity && SEVERITY_GRADIENT[point.severity]) || interpolateColor(intensity)

        return (
          <CircleMarker
            key={`hm-${i}-${point.lat}-${point.lon}`}
            center={[point.lat, point.lon]}
            radius={radius}
            pathOptions={{
              color: color,
              fillColor: color,
              fillOpacity: opacity,
              weight: 1,
              opacity: opacity * 0.6,
            }}
          >
            <Popup>
              <div className="text-xs space-y-0.5">
                {point.constraint_type && (
                  <p className="font-semibold capitalize">{point.constraint_type}</p>
                )}
                {point.severity && <p>Severity: {point.severity}</p>}
                {point.detail && <p>{point.detail}</p>}
                <p className="text-muted-foreground">
                  Weight: {point.weight.toFixed(1)}
                </p>
              </div>
            </Popup>
          </CircleMarker>
        )
      })}
    </>
  )
}

function interpolateColor(t: number): string {
  // Green (low) → Yellow (mid) → Red (high)
  if (t < 0.5) {
    const g = Math.round(200 - t * 200)
    const r = Math.round(t * 2 * 255)
    return `rgb(${r}, ${g}, 50)`
  }
  const r = 255
  const g = Math.round(200 * (1 - (t - 0.5) * 2))
  return `rgb(${r}, ${g}, 50)`
}
