import { expect, test } from "@playwright/test"

// Trace viewer is a standalone HTML page — no auth required.
// It uses the /assessments/quick endpoint which is public.
test.use({ storageState: { cookies: [], origins: [] } })

test.describe("Trace Viewer Page Layout", () => {
  test("Page loads with correct title", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page).toHaveTitle("Digital Surveyor — Pipeline Trace Viewer")
  })

  test("Header and description are visible", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page.getByRole("heading", { name: "Pipeline Trace Viewer" })).toBeVisible()
    await expect(page.getByText("Enter a postcode and run an assessment")).toBeVisible()
  })

  test("Controls are present", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page.locator("#postcode")).toBeVisible()
    await expect(page.locator("#runBtn")).toBeVisible()
    await expect(page.getByText("Paste JSON")).toBeVisible()
  })

  test("Empty state is shown initially", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page.locator("#empty")).toBeVisible()
    await expect(page.getByText("No trace loaded")).toBeVisible()
  })

  test("Results area is empty initially", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page.locator("#results")).toBeEmpty()
  })
})

test.describe("Trace Viewer — Run Trace", () => {
  test("Running trace with valid postcode shows results", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    // Status should show "Running assessment..."
    await expect(page.locator("#status")).toHaveText("Running assessment...")

    // Wait for results to appear (summary bar)
    await expect(page.locator(".summary-bar")).toBeVisible({ timeout: 30000 })

    // Empty state should be hidden
    await expect(page.locator("#empty")).toBeHidden()
  })

  test("Summary bar shows all expected fields", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    await expect(page.locator(".summary-bar")).toBeVisible({ timeout: 30000 })

    // Check summary labels (scoped to the summary bar to avoid ambiguity)
    const summary = page.locator(".summary-bar")
    await expect(summary.getByText("Trace ID")).toBeVisible()
    await expect(summary.getByText("Postcode", { exact: true })).toBeVisible()
    await expect(summary.getByText("Duration")).toBeVisible()
    await expect(summary.getByText("API Calls")).toBeVisible()
    await expect(summary.getByText("Cache Hits")).toBeVisible()
    await expect(summary.getByText("Cache Misses")).toBeVisible()
    await expect(summary.getByText("Result")).toBeVisible()
  })

  test("Stage timeline is rendered", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    await expect(page.locator(".stage-timeline")).toBeVisible({ timeout: 30000 })
    // At least one stage bar should be present
    await expect(page.locator(".stage-bar").first()).toBeVisible()
  })

  test("Filter chips are rendered", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    await expect(page.locator(".filter-bar")).toBeVisible({ timeout: 30000 })
    await expect(page.getByText("Filter:")).toBeVisible()
    // At least one filter chip should exist
    await expect(page.locator(".filter-chip").first()).toBeVisible()
  })

  test("Events are rendered in the events container", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    await expect(page.locator(".events-container")).toBeVisible({ timeout: 30000 })
    // Should have multiple event rows
    await expect(page.locator(".event").first()).toBeVisible()
    const eventCount = await page.locator(".event").count()
    expect(eventCount).toBeGreaterThan(3)
  })

  test("Status shows completion time after trace", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    // Wait for completion — status should show "Done in Xms"
    await expect(page.locator("#status")).toHaveText(/Done in \d+(\.\d+)?ms/, {
      timeout: 30000,
    })
  })

  test("Run button is re-enabled after trace completes", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    // Wait for completion
    await expect(page.locator("#status")).toHaveText(/Done in/, { timeout: 30000 })
    await expect(page.locator("#runBtn")).toBeEnabled()
  })

  test("Overall rating badge is displayed", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()

    await expect(page.locator(".summary-bar")).toBeVisible({ timeout: 30000 })
    await expect(page.locator(".rating-badge").first()).toBeVisible()
  })

  test("Pressing Enter in postcode input triggers trace", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#postcode").press("Enter")

    await expect(page.locator("#status")).toHaveText("Running assessment...")
    await expect(page.locator(".summary-bar")).toBeVisible({ timeout: 30000 })
  })
})

test.describe("Trace Viewer — Error Handling", () => {
  test("Empty postcode does not trigger trace", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    // Leave postcode empty and click Run
    await page.locator("#runBtn").click()

    // Status should remain empty, empty state should still be visible
    await expect(page.locator("#status")).toHaveText("")
    await expect(page.locator("#empty")).toBeVisible()
  })

  test("Invalid postcode shows error in status", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("ZZZZZZ")
    await page.locator("#runBtn").click()

    // Should show an error message in status
    await expect(page.locator("#status")).toHaveText(/Error:/, { timeout: 15000 })

    // Empty state should reappear
    await expect(page.locator("#empty")).toBeVisible()
  })

  test("Non-existent postcode shows error in status", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("ZZ99 9ZZ")
    await page.locator("#runBtn").click()

    await expect(page.locator("#status")).toHaveText(/Error:/, { timeout: 15000 })
  })
})

test.describe("Trace Viewer — Filter Chips", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/trace-viewer.html")
    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator(".filter-bar")).toBeVisible({ timeout: 30000 })
  })

  test("All filter chips are active by default", async ({ page }) => {
    const chips = page.locator(".filter-chip")
    const count = await chips.count()
    expect(count).toBeGreaterThan(0)

    for (let i = 0; i < count; i++) {
      await expect(chips.nth(i)).toHaveClass(/active/)
    }
  })

  test("Clicking a filter chip toggles it", async ({ page }) => {
    const firstChip = page.locator(".filter-chip").first()

    // Click to activate only this chip (deactivates others)
    await firstChip.click()

    // The chip should remain active
    await expect(firstChip).toHaveClass(/active/)
  })

  test("Clicking a filter chip filters events", async ({ page }) => {
    const totalEventsBefore = await page.locator(".event").count()

    // Click on the STAGE filter chip to show only stage events
    const stageChip = page.locator(".filter-chip", { hasText: "STAGE" })
    await stageChip.click()

    // Event count should change (fewer events visible)
    const totalEventsAfter = await page.locator(".event").count()
    expect(totalEventsAfter).toBeLessThan(totalEventsBefore)

    // Remaining events should all be stage_start type
    const visibleEvents = page.locator(".event")
    const count = await visibleEvents.count()
    for (let i = 0; i < count; i++) {
      await expect(visibleEvents.nth(i)).toHaveAttribute("data-type", "stage_start")
    }
  })
})

test.describe("Trace Viewer — Event Types", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/trace-viewer.html")
    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator(".events-container")).toBeVisible({ timeout: 30000 })
  })

  test("Stage start events are present", async ({ page }) => {
    await expect(page.locator('.event[data-type="stage_start"]').first()).toBeVisible()
  })

  test("Stage end events are present", async ({ page }) => {
    await expect(page.locator('.event[data-type="stage_end"]').first()).toBeVisible()
  })

  test("API call events are present", async ({ page }) => {
    await expect(page.locator('.event[data-type="api_call"]').first()).toBeVisible()
  })

  test("Events show elapsed time", async ({ page }) => {
    const firstTime = page.locator(".event-time").first()
    await expect(firstTime).toHaveText(/\d+(\.\d+)?ms/)
  })
})

test.describe("Trace Viewer — Multiple Runs", () => {
  test("Can run a second trace after the first", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    // First run
    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator(".summary-bar")).toBeVisible({ timeout: 30000 })

    // Second run with different postcode
    await page.locator("#postcode").fill("SW1A 1AA")
    await page.locator("#runBtn").click()

    // Wait for new results
    await expect(page.locator("#status")).toHaveText(/Done in/, { timeout: 30000 })

    // Summary bar should still be visible with new data
    await expect(page.locator(".summary-bar")).toBeVisible()
  })
})

// ---------------------------------------------------------------------------
// AI Insights tests (mocked SSE streaming — no Ollama required)
// ---------------------------------------------------------------------------

// Helper: build a mock SSE response body with stage events and a done event
function buildMockSSE(stages: Record<string, { analysis: string; elapsed_ms: number }>, overall: { overall_summary: string; total_elapsed_ms: number; model: string }): string {
  let body = ""
  for (const [stage, insight] of Object.entries(stages)) {
    body += `event: stage\ndata: ${JSON.stringify({ stage, ...insight })}\n\n`
  }
  body += `event: done\ndata: ${JSON.stringify(overall)}\n\n`
  return body
}

function buildMockSSEError(error: string, model: string): string {
  return `event: error\ndata: ${JSON.stringify({ error, model })}\n\n`
}

const MOCK_STAGES = {
  "1. Geocoding": {
    analysis:
      "This stage resolved BN1 1AB to coordinates via postcodes.io in 95ms. The API returned a 200 response with lat/lon values, which is critical for all subsequent geospatial lookups.",
    elapsed_ms: 420,
  },
  "2. Feature Fetching": {
    analysis:
      "The pipeline fell back to Overpass API because no OS API key was configured. OSM data quality for road geometry is generally adequate but lacks the precision of OS MasterMap.",
    elapsed_ms: 380,
  },
}

const MOCK_OVERALL = {
  overall_summary:
    "The assessment for BN1 1AB completed with GREEN rating. Road width and gradient are within acceptable limits for a 7.5t box truck. The main limitation is reliance on OSM data rather than OS MasterMap.",
  total_elapsed_ms: 1200,
  model: "llama3.2:latest",
}

test.describe("Trace Viewer — AI Insights", () => {
  test("AI button is disabled before trace runs", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await expect(page.locator("#aiBtn")).toBeDisabled()
  })

  test("AI button is enabled after trace completes", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    await expect(page.locator("#aiBtn")).toBeEnabled()
  })

  test("Clicking AI button shows loading state", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // Mock the SSE endpoint with a delayed response to observe loading state
    await page.route("**/api/v1/trace/ai-insights/stream", async (route) => {
      await new Promise((r) => setTimeout(r, 500))
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: buildMockSSE(MOCK_STAGES, MOCK_OVERALL),
      })
    })

    await page.locator("#aiBtn").click()

    // Status should show requesting
    await expect(page.locator("#status")).toHaveText(
      "Requesting AI analysis…",
    )

    // Loading placeholders should appear
    await expect(page.locator(".ai-loading").first()).toBeVisible()
  })

  test("Successful AI insights render inline after stages", async ({
    page,
  }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // Mock the SSE streaming endpoint
    await page.route("**/api/v1/trace/ai-insights/stream", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: buildMockSSE(MOCK_STAGES, MOCK_OVERALL),
      })
    })

    await page.locator("#aiBtn").click()

    // Wait for insights to appear
    await expect(page.locator(".ai-insight").first()).toBeVisible({
      timeout: 10000,
    })

    // Should have AI insight blocks
    const insightCount = await page.locator(".ai-insight").count()
    expect(insightCount).toBeGreaterThanOrEqual(1)

    // Insight text should contain the mocked analysis
    await expect(page.locator(".ai-insight-text").first()).toContainText(
      "postcodes.io",
    )

    // Status should show completion
    await expect(page.locator("#status")).toContainText(
      "AI analysis complete",
    )
  })

  test("Ollama unavailable shows friendly error message", async ({
    page,
  }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // Mock the SSE endpoint with an error event
    await page.route("**/api/v1/trace/ai-insights/stream", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: buildMockSSEError(
          "Ollama is not running. Start it with `ollama serve` and ensure the model is pulled.",
          "llama3.2:latest",
        ),
      })
    })

    await page.locator("#aiBtn").click()

    // Should show AI error block
    await expect(page.locator(".ai-error")).toBeVisible({ timeout: 10000 })
    await expect(page.locator(".ai-error")).toContainText("not running")

    // Status should indicate unavailability
    await expect(page.locator("#status")).toContainText("AI unavailable")
  })

  test("Overall AI summary is rendered", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // Mock the SSE streaming endpoint
    await page.route("**/api/v1/trace/ai-insights/stream", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: buildMockSSE(MOCK_STAGES, MOCK_OVERALL),
      })
    })

    await page.locator("#aiBtn").click()

    // Wait for overall summary
    await expect(page.locator(".ai-overall-summary")).toBeVisible({
      timeout: 10000,
    })
    await expect(
      page.locator(".ai-overall-summary .ai-insight-text"),
    ).toContainText("GREEN rating")
  })

  test("New trace clears previous AI insights", async ({ page }) => {
    await page.goto("/trace-viewer.html")

    // First trace
    await page.locator("#postcode").fill("BN1 1AB")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // Mock and get AI insights via SSE
    await page.route("**/api/v1/trace/ai-insights/stream", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: buildMockSSE(MOCK_STAGES, MOCK_OVERALL),
      })
    })

    await page.locator("#aiBtn").click()
    await expect(page.locator(".ai-insight").first()).toBeVisible({
      timeout: 10000,
    })

    // Run a second trace — AI insights should clear
    // Unroute the mock first to avoid conflict
    await page.unroute("**/api/v1/trace/ai-insights/stream")

    await page.locator("#postcode").fill("SW1A 1AA")
    await page.locator("#runBtn").click()
    await expect(page.locator("#status")).toHaveText(/Done in/, {
      timeout: 30000,
    })

    // AI insights should be gone
    await expect(page.locator(".ai-insight")).toHaveCount(0)
    await expect(page.locator(".ai-overall-summary")).toHaveCount(0)

    // AI button should be enabled for new trace
    await expect(page.locator("#aiBtn")).toBeEnabled()
  })
})
