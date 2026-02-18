import { Briefcase, Calendar, MapPin, Trash2, ArrowRight } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { useJobs, useDeleteJob, type JobItem } from "@/hooks/useJobs"

const statusColors: Record<string, string> = {
  pending: "bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200",
  scheduled: "bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-200",
  confirmed: "bg-indigo-100 text-indigo-800 dark:bg-indigo-900 dark:text-indigo-200",
  in_progress: "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  completed: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  cancelled: "bg-gray-100 text-gray-800 dark:bg-gray-900 dark:text-gray-200",
}

interface Props {
  statusFilter?: string
  onSelectJob: (jobId: string) => void
  selectedJobId: string | null
}

export default function JobList({ statusFilter, onSelectJob, selectedJobId }: Props) {
  const { data: jobs, isLoading } = useJobs(statusFilter)
  const deleteMutation = useDeleteJob()

  const handleDelete = (e: React.MouseEvent, jobId: string) => {
    e.stopPropagation()
    if (window.confirm("Delete this job?")) {
      deleteMutation.mutate(jobId)
    }
  }

  if (isLoading) {
    return (
      <div className="space-y-2">
        {[1, 2, 3].map((i) => (
          <div key={i} className="h-16 animate-pulse rounded-lg bg-muted" />
        ))}
      </div>
    )
  }

  if (!jobs || jobs.length === 0) {
    return (
      <div className="py-8 text-center text-sm text-muted-foreground">
        <Briefcase className="mx-auto mb-2 size-8 opacity-50" />
        <p>No jobs yet</p>
        <p className="mt-1">Create your first job above</p>
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {jobs.map((job: JobItem) => (
        <div
          key={job.id}
          onClick={() => onSelectJob(job.id)}
          className={`flex items-center justify-between rounded-lg border p-3 cursor-pointer transition-colors hover:bg-muted/50 ${
            selectedJobId === job.id ? "border-primary bg-muted/50" : ""
          }`}
          data-testid={`job-item-${job.id}`}
        >
          <div className="flex items-center gap-3 min-w-0">
            <Briefcase className="size-4 shrink-0 text-muted-foreground" />
            <div className="min-w-0">
              <p className="text-sm font-medium truncate">{job.customer_name}</p>
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <MapPin className="size-3" />
                <span className="truncate">
                  {job.pickup_postcode} <ArrowRight className="inline size-3" />{" "}
                  {job.destination_postcode}
                </span>
              </div>
              {job.scheduled_date && (
                <div className="flex items-center gap-1 text-xs text-muted-foreground mt-0.5">
                  <Calendar className="size-3" />
                  <span>{new Date(job.scheduled_date).toLocaleDateString()}</span>
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <Badge variant="secondary" className={statusColors[job.status] || ""}>
              {job.status.replace(/_/g, " ")}
            </Badge>
            <Button
              variant="ghost"
              size="icon"
              className="size-7"
              onClick={(e) => handleDelete(e, job.id)}
              data-testid={`job-delete-${job.id}`}
            >
              <Trash2 className="size-3.5 text-muted-foreground" />
            </Button>
          </div>
        </div>
      ))}
    </div>
  )
}
