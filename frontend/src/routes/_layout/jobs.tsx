import { useState, useCallback } from "react"
import { createFileRoute } from "@tanstack/react-router"
import { Filter } from "lucide-react"
import { MapContainer, TileLayer } from "react-leaflet"
import "@/lib/leaflet-patch"
import { Badge } from "@/components/ui/badge"
import JobForm from "@/components/Jobs/JobForm"
import JobList from "@/components/Jobs/JobList"
import JobDetail from "@/components/Jobs/JobDetail"
import HeatmapOverlay from "@/components/Map/HeatmapOverlay"
import { useConstraintHeatmap } from "@/hooks/useJobs"

export const Route = createFileRoute("/_layout/jobs")({
  component: JobsPage,
  head: () => ({
    meta: [{ title: "Jobs - Digital Surveyor" }],
  }),
})

const STATUS_FILTERS = [
  { value: undefined, label: "All" },
  { value: "pending", label: "Pending" },
  { value: "scheduled", label: "Scheduled" },
  { value: "confirmed", label: "Confirmed" },
  { value: "in_progress", label: "In Progress" },
  { value: "completed", label: "Completed" },
]

function JobsPage() {
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null)
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined)
  const [showHeatmap, setShowHeatmap] = useState(false)
  const { data: heatmapPoints } = useConstraintHeatmap()

  const handleJobCreated = useCallback((jobId: string) => {
    setSelectedJobId(jobId)
  }, [])

  const handleSelectJob = useCallback((jobId: string) => {
    setSelectedJobId((prev) => (prev === jobId ? null : jobId))
  }, [])

  return (
    <div className="-m-6 md:-m-8 flex h-[calc(100vh-4rem)]">
      {/* Map with heatmap overlay */}
      <div className="relative hidden md:block md:w-[60%]">
        <MapContainer
          center={[51.0, -0.2]}
          zoom={9}
          className="h-full w-full"
          scrollWheelZoom
        >
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          {showHeatmap && heatmapPoints && (
            <HeatmapOverlay points={heatmapPoints} />
          )}
        </MapContainer>

        {/* Heatmap toggle */}
        <div className="absolute top-3 right-3 z-[1000]">
          <button
            onClick={() => setShowHeatmap(!showHeatmap)}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium shadow-md transition-colors ${
              showHeatmap
                ? "bg-primary text-primary-foreground"
                : "bg-background text-foreground border"
            }`}
          >
            Heatmap {showHeatmap ? "ON" : "OFF"}
          </button>
        </div>
      </div>

      {/* Panel */}
      <div className="w-full md:w-[40%] overflow-y-auto border-l bg-background p-5 space-y-4">
        <JobForm onCreated={handleJobCreated} />

        {/* Status filter */}
        <div className="flex items-center gap-2">
          <Filter className="size-3.5 text-muted-foreground" />
          <div className="flex flex-wrap gap-1">
            {STATUS_FILTERS.map((f) => (
              <Badge
                key={f.label}
                variant={statusFilter === f.value ? "default" : "outline"}
                className="cursor-pointer text-xs"
                onClick={() => setStatusFilter(f.value)}
              >
                {f.label}
              </Badge>
            ))}
          </div>
        </div>

        {/* Job list */}
        <JobList
          statusFilter={statusFilter}
          onSelectJob={handleSelectJob}
          selectedJobId={selectedJobId}
        />

        {/* Job detail */}
        {selectedJobId && <JobDetail jobId={selectedJobId} />}
      </div>
    </div>
  )
}
