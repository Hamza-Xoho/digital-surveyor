import { useState } from "react"
import { Loader2, Plus, ChevronDown } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useCreateJob } from "@/hooks/useJobs"
import { useVehicleProfiles } from "@/hooks/useVehicles"

interface Props {
  onCreated?: (jobId: string) => void
}

export default function JobForm({ onCreated }: Props) {
  const [isOpen, setIsOpen] = useState(false)
  const [showMore, setShowMore] = useState(false)
  const [customerName, setCustomerName] = useState("")
  const [customerEmail, setCustomerEmail] = useState("")
  const [customerPhone, setCustomerPhone] = useState("")
  const [pickup, setPickup] = useState("")
  const [destination, setDestination] = useState("")
  const [scheduledDate, setScheduledDate] = useState("")
  const [departureTime, setDepartureTime] = useState("")
  const [crewSize, setCrewSize] = useState("2")
  const [vehicleClass, setVehicleClass] = useState("")
  const [notes, setNotes] = useState("")
  const mutation = useCreateJob()
  const { data: vehicles } = useVehicleProfiles()

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!customerName.trim() || !pickup.trim() || !destination.trim()) return

    mutation.mutate(
      {
        customer_name: customerName.trim(),
        pickup_postcode: pickup.trim(),
        destination_postcode: destination.trim(),
        customer_email: customerEmail.trim() || null,
        customer_phone: customerPhone.trim() || null,
        scheduled_date: scheduledDate || null,
        departure_time: departureTime || null,
        crew_size: parseInt(crewSize) || 2,
        vehicle_class: vehicleClass || null,
        notes: notes.trim() || null,
      },
      {
        onSuccess: (data) => {
          setCustomerName("")
          setCustomerEmail("")
          setCustomerPhone("")
          setPickup("")
          setDestination("")
          setScheduledDate("")
          setDepartureTime("")
          setCrewSize("2")
          setVehicleClass("")
          setNotes("")
          setIsOpen(false)
          onCreated?.(data.id)
        },
      },
    )
  }

  if (!isOpen) {
    return (
      <Button onClick={() => setIsOpen(true)} className="w-full" data-testid="job-create-toggle">
        <Plus className="mr-2 size-4" />
        New Job
      </Button>
    )
  }

  return (
    <Card>
      <CardContent className="pt-4">
        <form onSubmit={handleSubmit} className="space-y-3">
          {/* Required fields - always visible */}
          <div>
            <Label htmlFor="customer_name" className="text-xs">Customer Name *</Label>
            <Input
              id="customer_name"
              placeholder="John Smith"
              value={customerName}
              onChange={(e) => setCustomerName(e.target.value)}
              className="mt-1 h-8 text-sm"
              data-testid="job-customer-name"
            />
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <Label htmlFor="job_pickup" className="text-xs">Pickup *</Label>
              <Input
                id="job_pickup"
                placeholder="BN1 8YJ"
                value={pickup}
                onChange={(e) => setPickup(e.target.value)}
                className="mt-1 h-8 text-sm"
                data-testid="job-pickup"
              />
            </div>
            <div>
              <Label htmlFor="job_destination" className="text-xs">Destination *</Label>
              <Input
                id="job_destination"
                placeholder="RH12 3PQ"
                value={destination}
                onChange={(e) => setDestination(e.target.value)}
                className="mt-1 h-8 text-sm"
                data-testid="job-destination"
              />
            </div>
          </div>

          {/* Optional fields - expandable */}
          {!showMore ? (
            <Button variant="ghost" size="sm" className="w-full text-xs text-muted-foreground h-7" type="button" onClick={() => setShowMore(true)}>
              More details
              <ChevronDown className="ml-1 size-3" />
            </Button>
          ) : (
            <div className="space-y-3 pt-1">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label htmlFor="customer_email" className="text-xs text-muted-foreground">
                    Email
                  </Label>
                  <Input
                    id="customer_email"
                    type="email"
                    placeholder="john@example.com"
                    value={customerEmail}
                    onChange={(e) => setCustomerEmail(e.target.value)}
                    className="mt-1 h-8 text-sm"
                  />
                </div>
                <div>
                  <Label htmlFor="customer_phone" className="text-xs text-muted-foreground">
                    Phone
                  </Label>
                  <Input
                    id="customer_phone"
                    placeholder="07123 456789"
                    value={customerPhone}
                    onChange={(e) => setCustomerPhone(e.target.value)}
                    className="mt-1 h-8 text-sm"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label htmlFor="scheduled_date" className="text-xs text-muted-foreground">
                    Date
                  </Label>
                  <Input
                    id="scheduled_date"
                    type="date"
                    value={scheduledDate}
                    onChange={(e) => setScheduledDate(e.target.value)}
                    className="mt-1 h-8 text-sm"
                  />
                </div>
                <div>
                  <Label htmlFor="departure_time" className="text-xs text-muted-foreground">
                    Departure
                  </Label>
                  <Input
                    id="departure_time"
                    type="time"
                    value={departureTime}
                    onChange={(e) => setDepartureTime(e.target.value)}
                    className="mt-1 h-8 text-sm"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <Label htmlFor="crew_size" className="text-xs text-muted-foreground">
                    Crew Size
                  </Label>
                  <Input
                    id="crew_size"
                    type="number"
                    min="1"
                    max="10"
                    value={crewSize}
                    onChange={(e) => setCrewSize(e.target.value)}
                    className="mt-1 h-8 text-sm"
                  />
                </div>
                <div>
                  <Label htmlFor="vehicle_class" className="text-xs text-muted-foreground">
                    Vehicle
                  </Label>
                  <select
                    id="vehicle_class"
                    value={vehicleClass}
                    onChange={(e) => setVehicleClass(e.target.value)}
                    className="mt-1 flex h-8 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm transition-colors"
                  >
                    <option value="">Any</option>
                    {vehicles?.map((v) => (
                      <option key={v.vehicle_class} value={v.vehicle_class}>
                        {v.name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <Label htmlFor="job_notes" className="text-xs text-muted-foreground">
                  Notes
                </Label>
                <Input
                  id="job_notes"
                  placeholder="Special instructions..."
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  className="mt-1 h-8 text-sm"
                />
              </div>
            </div>
          )}

          {mutation.error && (
            <p className="text-sm text-destructive">{mutation.error.message}</p>
          )}

          <div className="flex gap-2">
            <Button
              type="submit"
              size="sm"
              className="flex-1"
              disabled={
                mutation.isPending ||
                !customerName.trim() ||
                !pickup.trim() ||
                !destination.trim()
              }
              data-testid="job-create-button"
            >
              {mutation.isPending ? (
                <>
                  <Loader2 className="mr-2 size-4 animate-spin" />
                  Creating...
                </>
              ) : (
                "Create Job"
              )}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setIsOpen(false)}
            >
              Cancel
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  )
}
