import { useState } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useSubmitFeedback } from "@/hooks/useJobs"

interface Props {
  jobId: string
  onSubmitted?: () => void
}

export default function FeedbackForm({ jobId, onSubmitted }: Props) {
  const [driverName, setDriverName] = useState("")
  const [description, setDescription] = useState("")
  const [roadCondition, setRoadCondition] = useState("")
  const [accessDifficulty, setAccessDifficulty] = useState("")
  const [parkingAvailable, setParkingAvailable] = useState<string>("")
  const [parkingNotes, setParkingNotes] = useState("")
  const [recommendations, setRecommendations] = useState("")
  const [overallRating, setOverallRating] = useState("")
  const mutation = useSubmitFeedback()

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!driverName.trim()) return

    mutation.mutate(
      {
        job_id: jobId,
        driver_name: driverName.trim(),
        description: description.trim() || null,
        road_condition: roadCondition || null,
        access_difficulty: accessDifficulty || null,
        parking_available:
          parkingAvailable === "yes" ? true : parkingAvailable === "no" ? false : null,
        parking_notes: parkingNotes.trim() || null,
        recommendations: recommendations.trim() || null,
        overall_rating: overallRating ? parseInt(overallRating) : null,
      },
      {
        onSuccess: () => {
          setDriverName("")
          setDescription("")
          setRoadCondition("")
          setAccessDifficulty("")
          setParkingAvailable("")
          setParkingNotes("")
          setRecommendations("")
          setOverallRating("")
          onSubmitted?.()
        },
      },
    )
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-3 border rounded-lg p-3">
      <div>
        <Label htmlFor="fb_driver" className="text-xs">
          Driver Name
        </Label>
        <Input
          id="fb_driver"
          placeholder="Driver name"
          value={driverName}
          onChange={(e) => setDriverName(e.target.value)}
          className="mt-1"
          data-testid="feedback-driver-name"
        />
      </div>

      <div>
        <Label htmlFor="fb_desc" className="text-xs">
          Description
        </Label>
        <Input
          id="fb_desc"
          placeholder="General observations..."
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          className="mt-1"
        />
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div>
          <Label htmlFor="fb_road" className="text-xs text-muted-foreground">
            Road Condition
          </Label>
          <select
            id="fb_road"
            value={roadCondition}
            onChange={(e) => setRoadCondition(e.target.value)}
            className="mt-1 flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm"
          >
            <option value="">--</option>
            <option value="good">Good</option>
            <option value="fair">Fair</option>
            <option value="poor">Poor</option>
          </select>
        </div>
        <div>
          <Label htmlFor="fb_access" className="text-xs text-muted-foreground">
            Access Difficulty
          </Label>
          <select
            id="fb_access"
            value={accessDifficulty}
            onChange={(e) => setAccessDifficulty(e.target.value)}
            className="mt-1 flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm"
          >
            <option value="">--</option>
            <option value="easy">Easy</option>
            <option value="moderate">Moderate</option>
            <option value="difficult">Difficult</option>
          </select>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div>
          <Label htmlFor="fb_parking" className="text-xs text-muted-foreground">
            Parking Available
          </Label>
          <select
            id="fb_parking"
            value={parkingAvailable}
            onChange={(e) => setParkingAvailable(e.target.value)}
            className="mt-1 flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm"
          >
            <option value="">--</option>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
        </div>
        <div>
          <Label htmlFor="fb_rating" className="text-xs text-muted-foreground">
            Rating (1-5)
          </Label>
          <Input
            id="fb_rating"
            type="number"
            min="1"
            max="5"
            value={overallRating}
            onChange={(e) => setOverallRating(e.target.value)}
            className="mt-1"
          />
        </div>
      </div>

      {parkingAvailable === "no" && (
        <div>
          <Label htmlFor="fb_parking_notes" className="text-xs text-muted-foreground">
            Parking Notes
          </Label>
          <Input
            id="fb_parking_notes"
            placeholder="Parking issues..."
            value={parkingNotes}
            onChange={(e) => setParkingNotes(e.target.value)}
            className="mt-1"
          />
        </div>
      )}

      <div>
        <Label htmlFor="fb_recs" className="text-xs text-muted-foreground">
          Recommendations
        </Label>
        <Input
          id="fb_recs"
          placeholder="Suggestions for future jobs..."
          value={recommendations}
          onChange={(e) => setRecommendations(e.target.value)}
          className="mt-1"
        />
      </div>

      {mutation.error && (
        <p className="text-sm text-destructive">{mutation.error.message}</p>
      )}

      <div className="flex gap-2">
        <Button
          type="submit"
          size="sm"
          className="text-xs"
          disabled={mutation.isPending || !driverName.trim()}
          data-testid="feedback-submit"
        >
          {mutation.isPending ? (
            <Loader2 className="mr-1 size-3 animate-spin" />
          ) : null}
          Submit Feedback
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="text-xs"
          onClick={() => onSubmitted?.()}
        >
          Cancel
        </Button>
      </div>
    </form>
  )
}
