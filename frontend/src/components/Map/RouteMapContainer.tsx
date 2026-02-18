import { useEffect, useRef } from "react"
import {
  MapContainer as LeafletMap,
  TileLayer,
  Marker,
  Popup,
  useMap,
} from "react-leaflet"
import L from "leaflet"
import type { Map as LMap } from "leaflet"
import type { RoutePlanResult } from "@/hooks/useRoutePlanning"
import RouteOverlay from "./RouteOverlay"
import "@/lib/leaflet-patch"

const DEFAULT_CENTRE: [number, number] = [50.92, -0.13]
const DEFAULT_ZOOM = 10
const OSM_TILE_URL = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"

// Waypoint marker icons
const waypointIcon = (color: string, label: string) =>
  L.divIcon({
    className: "",
    html: `<div style="
      background: ${color};
      color: white;
      width: 24px; height: 24px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 12px;
      font-weight: 700;
      border: 2px solid white;
      box-shadow: 0 2px 4px rgba(0,0,0,0.3);
    ">${label}</div>`,
    iconSize: [24, 24],
    iconAnchor: [12, 12],
  })

const WAYPOINT_ICONS = [
  waypointIcon("#3b82f6", "O"), // Office - blue
  waypointIcon("#8b5cf6", "P"), // Pickup - violet
  waypointIcon("#dc2626", "D"), // Destination - red
]

interface Props {
  result: RoutePlanResult | null
  selectedLeg: number | null
}

function FitRouteBounds({ result }: { result: RoutePlanResult }) {
  const map = useMap()

  useEffect(() => {
    const allPoints: [number, number][] = []
    for (const leg of (result.legs ?? [])) {
      for (const pt of (leg.polyline ?? [])) {
        allPoints.push(pt)
      }
    }

    if (allPoints.length > 0) {
      const bounds = L.latLngBounds(allPoints.map(([lat, lon]) => [lat, lon]))
      map.fitBounds(bounds, { padding: [40, 40], maxZoom: 14 })
    }
  }, [result, map])

  return null
}

export default function RouteMapContainer({ result, selectedLeg }: Props) {
  const mapRef = useRef<LMap | null>(null)

  useEffect(() => {
    return () => {
      if (mapRef.current) {
        mapRef.current.remove()
        mapRef.current = null
      }
    }
  }, [])

  const tileUrl = import.meta.env.VITE_OS_API_KEY
    ? `https://api.os.uk/maps/raster/v1/zxy/Light_3857/{z}/{x}/{y}.png?key=${import.meta.env.VITE_OS_API_KEY}`
    : OSM_TILE_URL
  const attribution = import.meta.env.VITE_OS_API_KEY
    ? "\u00a9 Crown copyright and database rights Ordnance Survey"
    : "\u00a9 OpenStreetMap contributors"

  return (
    <LeafletMap
      ref={mapRef}
      center={DEFAULT_CENTRE}
      zoom={DEFAULT_ZOOM}
      className="h-full w-full"
      zoomControl={true}
    >
      <TileLayer url={tileUrl} attribution={attribution} maxZoom={20} />

      {result && (
        <>
          <FitRouteBounds result={result} />
          <RouteOverlay result={result} selectedLeg={selectedLeg} />

          {/* Waypoint markers */}
          {result.waypoints.map((wp, i) => (
            <Marker
              key={`wp-${i}`}
              position={[wp.lat, wp.lon]}
              icon={WAYPOINT_ICONS[i] || WAYPOINT_ICONS[0]}
            >
              <Popup>
                <div className="text-xs">
                  <p className="font-semibold">{wp.label}</p>
                  {wp.postcode && <p>{wp.postcode}</p>}
                </div>
              </Popup>
            </Marker>
          ))}
        </>
      )}
    </LeafletMap>
  )
}
