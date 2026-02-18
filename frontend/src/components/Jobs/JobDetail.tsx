import { useState } from "react"
import {
  Briefcase,
  Calendar,
  Clock,
  MapPin,
  Phone,
  Mail,
  Truck,
  Users,
  ArrowRight,
  CheckCircle,
  MessageSquare,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Separator } from "@/components/ui/separator"
import { useJobDetail, useUpdateJob, type FeedbackItem } from "@/hooks/useJobs"
import FeedbackForm from "./FeedbackForm"

const statusColors: Record<string, string> = {
  pending: "bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200",
  scheduled: "bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-200",
  confirmed: "bg-indigo-100 text-indigo-800 dark:bg-indigo-900 dark:text-indigo-200",
  in_progress: "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  completed: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  cancelled: "bg-gray-100 text-gray-800 dark:bg-gray-900 dark:text-gray-200",
}

const statusTransitions: Record<string, string[]> = {
  pending: ["scheduled", "confirmed", "cancelled"],
  scheduled: ["confirmed", "cancelled"],
  confirmed: ["in_progress", "cancelled"],
  in_progress: ["completed"],
  completed: [],
  cancelled: [],
}

interface Props {
  jobId: string
}

export default function JobDetail({ jobId }: Props) {
  const { data: job, isLoading } = useJobDetail(jobId)
  const updateMutation = useUpdateJob()
  const [showFeedback, setShowFeedback] = useState(false)

  if (isLoading) {
    return <div className="h-48 animate-pulse rounded-lg bg-muted" />
  }

  if (!job) {
    return (
      <div className="py-8 text-center text-sm text-muted-foreground">
        Job not found
      </div>
    )
  }

  const nextStatuses = statusTransitions[job.status] || []

  const handleStatusChange = (newStatus: string) => {
    updateMutation.mutate({ job_id: jobId, data: { status: newStatus } })
  }

  const formatDuration = (seconds: number | null) => {
    if (!seconds) return null
    const h = Math.floor(seconds / 3600)
    const m = Math.round((seconds % 3600) / 60)
    return h > 0 ? `${h}h ${m}m` : `${m}m`
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between">
            <CardTitle className="text-sm flex items-center gap-2">
              <Briefcase className="size-4" />
              {job.customer_name}
            </CardTitle>
            <Badge variant="secondary" className={statusColors[job.status] || ""}>
              {job.status.replace(/_/g, " ")}
            </Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {/* Route */}
          <div className="flex items-center gap-2 text-sm">
            <MapPin className="size-4 text-muted-foreground shrink-0" />
            <span className="font-medium">{job.pickup_postcode}</span>
            <ArrowRight className="size-3 text-muted-foreground" />
            <span className="font-medium">{job.destination_postcode}</span>
          </div>

          {/* Contact */}
          {(job.customer_email || job.customer_phone) && (
            <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
              {job.customer_email && (
                <span className="flex items-center gap-1">
                  <Mail className="size-3" />
                  {job.customer_email}
                </span>
              )}
              {job.customer_phone && (
                <span className="flex items-center gap-1">
                  <Phone className="size-3" />
                  {job.customer_phone}
                </span>
              )}
            </div>
          )}

          {/* Details grid */}
          <div className="grid grid-cols-2 gap-2 text-xs">
            {job.scheduled_date && (
              <div className="flex items-center gap-1.5 text-muted-foreground">
                <Calendar className="size-3" />
                {new Date(job.scheduled_date).toLocaleDateString()}
              </div>
            )}
            {job.departure_time && (
              <div className="flex items-center gap-1.5 text-muted-foreground">
                <Clock className="size-3" />
                {job.departure_time}
              </div>
            )}
            <div className="flex items-center gap-1.5 text-muted-foreground">
              <Users className="size-3" />
              {job.crew_size} crew
              {job.crew_names ? ` (${job.crew_names})` : ""}
            </div>
            {job.vehicle_class && (
              <div className="flex items-center gap-1.5 text-muted-foreground">
                <Truck className="size-3" />
                {job.vehicle_class.replace(/_/g, " ")}
              </div>
            )}
          </div>

          {/* Duration */}
          {(job.estimated_duration_s || job.actual_duration_s) && (
            <div className="text-xs text-muted-foreground">
              {job.estimated_duration_s && (
                <span>Est: {formatDuration(job.estimated_duration_s)}</span>
              )}
              {job.actual_duration_s && (
                <span className="ml-3">
                  Actual: {formatDuration(job.actual_duration_s)}
                </span>
              )}
            </div>
          )}

          {/* Notes */}
          {job.notes && (
            <p className="text-xs text-muted-foreground border-l-2 pl-2">
              {job.notes}
            </p>
          )}

          {/* Status actions */}
          {nextStatuses.length > 0 && (
            <>
              <Separator />
              <div className="flex gap-2">
                {nextStatuses.map((s) => (
                  <Button
                    key={s}
                    variant={s === "cancelled" ? "outline" : "default"}
                    size="sm"
                    className="text-xs"
                    onClick={() => handleStatusChange(s)}
                    disabled={updateMutation.isPending}
                  >
                    {s === "completed" && <CheckCircle className="mr-1 size-3" />}
                    {s.replace(/_/g, " ")}
                  </Button>
                ))}
              </div>
            </>
          )}
        </CardContent>
      </Card>

      {/* Feedback section */}
      {job.status === "completed" && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm flex items-center gap-2">
                <MessageSquare className="size-4" />
                Driver Feedback
              </CardTitle>
              {!showFeedback && (
                <Button
                  variant="outline"
                  size="sm"
                  className="text-xs"
                  onClick={() => setShowFeedback(true)}
                >
                  Add Feedback
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {showFeedback && (
              <FeedbackForm
                jobId={jobId}
                onSubmitted={() => setShowFeedback(false)}
              />
            )}

            {job.feedback && job.feedback.length > 0 ? (
              <div className="space-y-2">
                {job.feedback.map((fb: FeedbackItem) => (
                  <div
                    key={fb.id}
                    className="rounded-lg border p-3 space-y-1"
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-sm font-medium">{fb.driver_name}</span>
                      {fb.overall_rating !== null && (
                        <Badge variant="outline">{fb.overall_rating}/5</Badge>
                      )}
                    </div>
                    {fb.description && (
                      <p className="text-xs text-muted-foreground">{fb.description}</p>
                    )}
                    <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
                      {fb.road_condition && <span>Road: {fb.road_condition}</span>}
                      {fb.access_difficulty && (
                        <span>Access: {fb.access_difficulty}</span>
                      )}
                      {fb.parking_available !== null && (
                        <span>
                          Parking: {fb.parking_available ? "Available" : "Difficult"}
                        </span>
                      )}
                    </div>
                    {fb.recommendations && (
                      <p className="text-xs text-muted-foreground italic">
                        {fb.recommendations}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              !showFeedback && (
                <p className="text-xs text-muted-foreground text-center py-2">
                  No feedback yet
                </p>
              )
            )}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
