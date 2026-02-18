import { createFileRoute } from "@tanstack/react-router"
import { ClipboardCheck, Truck, TrendingUp, AlertTriangle, CheckCircle2 } from "lucide-react"

import useAuth from "@/hooks/useAuth"
import { useAssessmentHistory } from "@/hooks/useAssessment"
import { useVehicleProfiles } from "@/hooks/useVehicles"
import StatsCard from "@/components/Dashboard/StatsCard"
import QuickAssessment from "@/components/Dashboard/QuickAssessment"
import RecentAssessments from "@/components/Dashboard/RecentAssessments"
import DataSourceStatus from "@/components/Dashboard/DataSourceStatus"

export const Route = createFileRoute("/_layout/")({
  component: Dashboard,
  head: () => ({
    meta: [{ title: "Dashboard - Digital Surveyor" }],
  }),
})

function Dashboard() {
  const { user: currentUser, isLoading: authLoading } = useAuth()
  const { data: assessments } = useAssessmentHistory()
  const { data: vehicles } = useVehicleProfiles()

  const assessmentCount = assessments?.length ?? 0
  const vehicleCount = vehicles?.length ?? 0

  const greenCount = assessments?.filter((a) => a.overall_rating === "GREEN").length ?? 0
  const amberCount = assessments?.filter((a) => a.overall_rating === "AMBER").length ?? 0
  const redCount = assessments?.filter((a) => a.overall_rating === "RED").length ?? 0
  const passRate =
    assessmentCount > 0 ? Math.round((greenCount / assessmentCount) * 100) : 0

  const passRateIcon = assessmentCount === 0 ? TrendingUp : passRate >= 50 ? CheckCircle2 : AlertTriangle
  const passRateColor = assessmentCount === 0 ? "text-muted-foreground" : passRate >= 50 ? "text-green-600" : "text-amber-500"
  const passRateDescription = assessmentCount > 0
    ? `${greenCount} green · ${amberCount} amber · ${redCount} red`
    : "No assessments yet"

  if (authLoading) {
    return (
      <div className="space-y-6">
        <div className="h-10 w-48 animate-pulse rounded bg-muted" />
        <div className="grid gap-4 md:grid-cols-3">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-24 animate-pulse rounded-lg bg-muted" />
          ))}
        </div>
      </div>
    )
  }

  const firstName = currentUser?.full_name?.split(" ")[0]

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">
          {firstName ? `Welcome back, ${firstName}` : "Dashboard"}
        </h1>
        <p className="text-muted-foreground">
          Vehicle access assessment for UK properties
        </p>
      </div>

      {/* Stats row */}
      <div className="grid gap-4 md:grid-cols-3">
        <StatsCard
          title="Assessments"
          value={assessmentCount}
          description={assessmentCount === 1 ? "assessment completed" : "assessments completed"}
          icon={ClipboardCheck}
          iconColor="text-blue-600"
        />
        <StatsCard
          title="Vehicles"
          value={vehicleCount}
          description="configured profiles"
          icon={Truck}
          iconColor="text-violet-600"
        />
        <StatsCard
          title="Access Rate"
          value={assessmentCount > 0 ? `${passRate}%` : "—"}
          description={passRateDescription}
          icon={passRateIcon}
          iconColor={passRateColor}
        />
      </div>

      {/* Main content grid */}
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="space-y-6">
          <QuickAssessment />
          <RecentAssessments />
        </div>
        <div className="space-y-6">
          <DataSourceStatus />
        </div>
      </div>
    </div>
  )
}
