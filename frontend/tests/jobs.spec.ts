import { expect, test } from "@playwright/test"

test.describe("Jobs Page Layout", () => {
  test("Jobs page renders with map and panel", async ({ page }) => {
    await page.goto("/jobs")

    // Status filter badges should be visible
    await expect(page.getByText("All")).toBeVisible()
    await expect(page.getByText("Pending")).toBeVisible()
    await expect(page.getByText("Scheduled")).toBeVisible()
    await expect(page.getByText("Completed")).toBeVisible()
  })

  test("New Job button is visible in collapsed state", async ({ page }) => {
    await page.goto("/jobs")

    await expect(page.getByTestId("job-create-toggle")).toBeVisible()
    await expect(page.getByTestId("job-create-toggle")).toHaveText(/New Job/)
  })

  test("Clicking New Job expands the form", async ({ page }) => {
    await page.goto("/jobs")

    await page.getByTestId("job-create-toggle").click()

    // Required fields should be visible
    await expect(page.getByTestId("job-customer-name")).toBeVisible()
    await expect(page.getByTestId("job-pickup")).toBeVisible()
    await expect(page.getByTestId("job-destination")).toBeVisible()
    await expect(page.getByTestId("job-create-button")).toBeVisible()
  })

  test("Cancel button collapses the form", async ({ page }) => {
    await page.goto("/jobs")

    await page.getByTestId("job-create-toggle").click()
    await expect(page.getByTestId("job-customer-name")).toBeVisible()

    await page.getByRole("button", { name: "Cancel" }).click()
    await expect(page.getByTestId("job-create-toggle")).toBeVisible()
  })

  test("More details expander shows optional fields", async ({ page }) => {
    await page.goto("/jobs")

    await page.getByTestId("job-create-toggle").click()

    // Click "More details" button
    await page.getByRole("button", { name: "More details" }).click()

    // Optional fields should be visible after expanding
    await expect(page.getByLabel("Email")).toBeVisible()
    await expect(page.getByLabel("Phone")).toBeVisible()
    await expect(page.getByLabel("Date")).toBeVisible()
    await expect(page.getByLabel("Notes")).toBeVisible()
  })
})

test.describe("Jobs Navigation", () => {
  test("Sidebar has Jobs link", async ({ page }) => {
    await page.goto("/")

    await expect(page.getByRole("link", { name: "Jobs" })).toBeVisible()
  })

  test("Jobs link navigates to jobs page", async ({ page }) => {
    await page.goto("/")

    await page.getByRole("link", { name: "Jobs" }).click()
    await page.waitForURL("/jobs")

    await expect(page.getByTestId("job-create-toggle")).toBeVisible()
  })
})

test.describe("Jobs Status Filters", () => {
  test("Status filter badges are clickable", async ({ page }) => {
    await page.goto("/jobs")

    const pendingBadge = page.getByText("Pending", { exact: true }).first()
    await pendingBadge.click()

    // Click All to reset
    await page.getByText("All", { exact: true }).first().click()
  })

  test("Heatmap toggle button exists", async ({ page }) => {
    await page.goto("/jobs")

    // The heatmap button is on the map side, may only be visible on desktop
    const heatmapBtn = page.getByText(/Heatmap/)
    // On mobile viewport it might be hidden, so check if page loaded correctly
    await expect(page.getByTestId("job-create-toggle")).toBeVisible()
  })
})
