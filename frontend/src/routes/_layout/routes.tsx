import { useState, useCallback } from "react"
import { createFileRoute } from "@tanstack/react-router"
import { Loader2, Route as RouteIcon } from "lucide-react"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import RouteMapContainer from "@/components/Map/RouteMapContainer"
import RoutePlanner from "@/components/Route/RoutePlanner"
import RouteSummary from "@/components/Route/RouteSummary"
import RouteHistory from "@/components/Route/RouteHistory"
import { usePlanRoute, useRouteDetail, type RoutePlanResult } from "@/hooks/useRoutePlanning"

export const Route = createFileRoute("/_layout/routes")({
  component: RoutesPage,
  head: () => ({
    meta: [{ title: "Route Planning - Digital Surveyor" }],
  }),
})

function RoutesPage() {
  const [results, setResults] = useState<RoutePlanResult[]>([])
  const [activeVehicleTab, setActiveVehicleTab] = useState<string>("")
  const [selectedLeg, setSelectedLeg] = useState<number | null>(null)
  const [selectedHistoryId, setSelectedHistoryId] = useState<string | null>(null)
  const mutation = usePlanRoute()
  const { data: historyRoute } = useRouteDetail(selectedHistoryId)

  const handlePlan = useCallback(
    (pickup: string, destination: string, vehicleClasses?: string[]) => {
      setSelectedHistoryId(null)
      setSelectedLeg(null)
      mutation.mutate(
        { pickup_postcode: pickup, destination_postcode: destination, vehicle_classes: vehicleClasses },
        {
          onSuccess: (data) => {
            setResults(data)
            if (data.length > 0) {
              setActiveVehicleTab(data[0].vehicle_class)
            }
          },
        },
      )
    },
    [mutation],
  )

  const handleSelectHistory = useCallback((routeId: string) => {
    setResults([])
    setSelectedLeg(null)
    setSelectedHistoryId(routeId)
  }, [])

  // Determine which result to display on the map
  const activeResult =
    historyRoute ||
    results.find((r) => r.vehicle_class === activeVehicleTab) ||
    null

  return (
    <div className="-m-6 md:-m-8 flex h-[calc(100vh-4rem)]">
      {/* Map — responsive split */}
      <div className="relative hidden md:block md:w-[60%]">
        <RouteMapContainer result={activeResult} selectedLeg={selectedLeg} />
      </div>

      {/* Panel — responsive width */}
      <div className="w-full md:w-[40%] overflow-y-auto border-l bg-background p-5 space-y-4">
        <RoutePlanner
          onSubmit={handlePlan}
          isLoading={mutation.isPending}
          error={mutation.error?.message}
        />

        {mutation.isPending && (
          <div className="flex flex-col items-center gap-3 text-muted-foreground py-6">
            <Loader2 className="size-8 animate-spin" />
            <p className="text-sm">Planning route...</p>
          </div>
        )}

        {!mutation.isPending && results.length === 0 && !historyRoute && !mutation.error && (
          <>
            <RouteHistory onSelectRoute={handleSelectHistory} />

            <div className="flex flex-col items-center gap-3 text-muted-foreground py-8">
              <RouteIcon className="size-12 opacity-30" />
              <div className="text-center">
                <p className="text-sm font-medium">No route planned yet</p>
                <p className="text-xs mt-1">
                  Enter pickup and destination postcodes above
                </p>
              </div>
            </div>
          </>
        )}

        {/* Plan results — one tab per vehicle class */}
        {results.length > 0 && (
          <Tabs value={activeVehicleTab} onValueChange={setActiveVehicleTab}>
            {results.length > 1 && (
              <TabsList className="w-full">
                {results.map((r) => (
                  <TabsTrigger
                    key={r.vehicle_class}
                    value={r.vehicle_class}
                    className="text-xs flex-1"
                    data-testid={`route-vehicle-tab-${r.vehicle_class}`}
                  >
                    {r.vehicle_class.replace(/_/g, " ")}
                  </TabsTrigger>
                ))}
              </TabsList>
            )}
            {results.map((r) => (
              <TabsContent key={r.vehicle_class} value={r.vehicle_class}>
                <RouteSummary
                  result={r}
                  selectedLeg={selectedLeg}
                  onLegSelect={setSelectedLeg}
                />
              </TabsContent>
            ))}
          </Tabs>
        )}

        {/* History route detail */}
        {historyRoute && (
          <RouteSummary
            result={historyRoute}
            selectedLeg={selectedLeg}
            onLegSelect={setSelectedLeg}
          />
        )}
      </div>
    </div>
  )
}
