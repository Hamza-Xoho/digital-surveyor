import { useState } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Badge } from "@/components/ui/badge"
import { useVehicleProfiles } from "@/hooks/useVehicles"

interface Props {
  onSubmit: (pickup: string, destination: string, vehicleClasses?: string[]) => void
  isLoading: boolean
  error?: string | null
}

export default function RoutePlanner({ onSubmit, isLoading, error }: Props) {
  const [pickup, setPickup] = useState("")
  const [destination, setDestination] = useState("")
  const [selectedVehicles, setSelectedVehicles] = useState<string[]>([])
  const { data: vehicles } = useVehicleProfiles()

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!pickup.trim() || !destination.trim()) return
    onSubmit(
      pickup.trim(),
      destination.trim(),
      selectedVehicles.length > 0 ? selectedVehicles : undefined,
    )
  }

  const toggleVehicle = (vc: string) => {
    setSelectedVehicles((prev) =>
      prev.includes(vc) ? prev.filter((v) => v !== vc) : [...prev, vc],
    )
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm">Plan Route</CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-3">
          {/* Office (pre-set, read-only) */}
          <div>
            <Label htmlFor="office" className="text-xs text-muted-foreground">
              From (Office)
            </Label>
            <Input
              id="office"
              value="16 Curf Way, Burgess Hill"
              disabled
              className="mt-1 text-xs bg-muted"
            />
          </div>

          {/* Pickup postcode */}
          <div>
            <Label htmlFor="pickup">Pickup Postcode</Label>
            <Input
              id="pickup"
              placeholder="e.g. BN1 8YJ"
              value={pickup}
              onChange={(e) => setPickup(e.target.value)}
              className="mt-1"
              data-testid="route-pickup-input"
            />
          </div>

          {/* Destination postcode */}
          <div>
            <Label htmlFor="destination">Destination Postcode</Label>
            <Input
              id="destination"
              placeholder="e.g. RH12 3PQ"
              value={destination}
              onChange={(e) => setDestination(e.target.value)}
              className="mt-1"
              data-testid="route-destination-input"
            />
          </div>

          {/* Vehicle selector */}
          {vehicles && vehicles.length > 0 && (
            <div>
              <Label className="text-xs text-muted-foreground">
                Vehicles (optional — leave empty for all)
              </Label>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {vehicles.map((v) => (
                  <Badge
                    key={v.vehicle_class}
                    variant={selectedVehicles.includes(v.vehicle_class) ? "default" : "outline"}
                    className="cursor-pointer text-xs"
                    onClick={() => toggleVehicle(v.vehicle_class)}
                  >
                    {v.name}
                  </Badge>
                ))}
              </div>
            </div>
          )}

          {error && (
            <p className="text-sm text-destructive" data-testid="route-error">
              {error}
            </p>
          )}

          <Button
            type="submit"
            className="w-full"
            disabled={isLoading || !pickup.trim() || !destination.trim()}
            data-testid="route-plan-button"
          >
            {isLoading ? (
              <>
                <Loader2 className="mr-2 size-4 animate-spin" />
                Planning route...
              </>
            ) : (
              "Plan Route"
            )}
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}
