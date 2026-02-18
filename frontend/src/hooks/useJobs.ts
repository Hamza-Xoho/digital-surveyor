import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { OpenAPI } from "@/client/core/OpenAPI"
import { getAccessToken } from "@/utils/token"

// --- Types ---

export interface JobItem {
  id: string
  route_id: string | null
  questionnaire_id: string | null
  customer_name: string
  customer_email: string | null
  customer_phone: string | null
  pickup_postcode: string
  destination_postcode: string
  scheduled_date: string | null
  departure_time: string | null
  crew_size: number
  crew_names: string | null
  vehicle_class: string | null
  status: string
  notes: string | null
  estimated_duration_s: number | null
  actual_duration_s: number | null
  completed_at: string | null
  created_at: string | null
}

export interface JobDetail extends JobItem {
  feedback: FeedbackItem[]
}

export interface FeedbackItem {
  id: string
  job_id: string
  driver_name: string
  constraint_type: string | null
  reported_severity: string | null
  latitude: number | null
  longitude: number | null
  description: string | null
  actual_measurement: number | null
  road_condition: string | null
  access_difficulty: string | null
  parking_available: boolean | null
  parking_notes: string | null
  recommendations: string | null
  overall_rating: number | null
  verified: boolean
  created_at: string | null
}

export interface HeatmapPoint {
  lat: number
  lon: number
  weight: number
  constraint_type?: string
  severity?: string
  detail?: string
}

export interface HotspotItem {
  lat: number
  lon: number
  count: number
  total_weight: number
  types: string[]
}

interface CreateJobParams {
  customer_name: string
  pickup_postcode: string
  destination_postcode: string
  customer_email?: string | null
  customer_phone?: string | null
  route_id?: string | null
  questionnaire_id?: string | null
  scheduled_date?: string | null
  departure_time?: string | null
  crew_size?: number
  crew_names?: string | null
  vehicle_class?: string | null
  notes?: string | null
  estimated_duration_s?: number | null
}

interface UpdateJobParams {
  job_id: string
  data: Record<string, unknown>
}

interface FeedbackParams {
  job_id: string
  driver_name: string
  constraint_type?: string | null
  reported_severity?: string | null
  latitude?: number | null
  longitude?: number | null
  description?: string | null
  actual_measurement?: number | null
  road_condition?: string | null
  access_difficulty?: string | null
  parking_available?: boolean | null
  parking_notes?: string | null
  recommendations?: string | null
  overall_rating?: number | null
}

// --- API calls ---

async function fetchJobs(status?: string): Promise<JobItem[]> {
  const token = getAccessToken()
  if (!token) return []

  const params = new URLSearchParams()
  if (status) params.set("status", status)

  const url = `${OpenAPI.BASE}/api/v1/jobs/${params.toString() ? `?${params}` : ""}`
  const res = await fetch(url, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    if (res.status === 401) return []
    throw new Error("Failed to fetch jobs")
  }
  const json = await res.json()
  return json.data ?? []
}

async function fetchJobDetail(jobId: string): Promise<JobDetail | null> {
  const token = getAccessToken()
  if (!token) return null

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/${jobId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) return null
  return res.json()
}

async function createJob(params: CreateJobParams): Promise<JobItem> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required")

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(params),
  })

  if (!res.ok) {
    let detail = "Failed to create job"
    try {
      const err = await res.json()
      detail = err.detail || detail
    } catch {
      detail = `Failed to create job (${res.status})`
    }
    throw new Error(detail)
  }
  return res.json()
}

async function updateJob({ job_id, data }: UpdateJobParams): Promise<JobItem> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required")

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/${job_id}`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(data),
  })
  if (!res.ok) throw new Error("Failed to update job")
  return res.json()
}

async function deleteJob(jobId: string): Promise<void> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required")

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/${jobId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) throw new Error("Failed to delete job")
}

async function submitFeedback(params: FeedbackParams): Promise<FeedbackItem> {
  const token = getAccessToken()
  if (!token) throw new Error("Login required")

  const { job_id, ...body } = params
  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/${job_id}/feedback`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error("Failed to submit feedback")
  return res.json()
}

async function fetchHeatmapConstraints(
  constraintType?: string,
  severity?: string,
): Promise<HeatmapPoint[]> {
  const token = getAccessToken()
  if (!token) return []

  const params = new URLSearchParams()
  if (constraintType) params.set("constraint_type", constraintType)
  if (severity) params.set("severity", severity)

  const url = `${OpenAPI.BASE}/api/v1/jobs/heatmap/constraints${params.toString() ? `?${params}` : ""}`
  const res = await fetch(url, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) return []
  return res.json()
}

async function fetchHeatmapFeedback(): Promise<HeatmapPoint[]> {
  const token = getAccessToken()
  if (!token) return []

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/heatmap/feedback`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) return []
  return res.json()
}

async function fetchHotspots(): Promise<HotspotItem[]> {
  const token = getAccessToken()
  if (!token) return []

  const res = await fetch(`${OpenAPI.BASE}/api/v1/jobs/heatmap/hotspots`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) return []
  return res.json()
}

// --- Hooks ---

export function useJobs(status?: string) {
  return useQuery<JobItem[]>({
    queryKey: ["jobs", status],
    queryFn: () => fetchJobs(status),
  })
}

export function useJobDetail(jobId: string | null) {
  return useQuery<JobDetail | null>({
    queryKey: ["jobs", jobId],
    queryFn: () => (jobId ? fetchJobDetail(jobId) : null),
    enabled: !!jobId,
  })
}

export function useCreateJob() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: createJob,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] })
    },
  })
}

export function useUpdateJob() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: updateJob,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] })
    },
  })
}

export function useDeleteJob() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: deleteJob,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] })
    },
  })
}

export function useSubmitFeedback() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: submitFeedback,
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: ["jobs", variables.job_id] })
    },
  })
}

export function useConstraintHeatmap(constraintType?: string, severity?: string) {
  return useQuery<HeatmapPoint[]>({
    queryKey: ["heatmap", "constraints", constraintType, severity],
    queryFn: () => fetchHeatmapConstraints(constraintType, severity),
  })
}

export function useFeedbackHeatmap() {
  return useQuery<HeatmapPoint[]>({
    queryKey: ["heatmap", "feedback"],
    queryFn: fetchHeatmapFeedback,
  })
}

export function useHotspots() {
  return useQuery<HotspotItem[]>({
    queryKey: ["heatmap", "hotspots"],
    queryFn: fetchHotspots,
  })
}
