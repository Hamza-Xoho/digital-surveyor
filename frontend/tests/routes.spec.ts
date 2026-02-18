import { expect, test } from "@playwright/test"

test.describe("Routes Page Layout", () => {
  test("Routes page renders with planner panel", async ({ page }) => {
    await page.goto("/routes")

    // Should show the route planning empty state
    await expect(page.getByText("No route planned yet")).toBeVisible({ timeout: 10000 })
  })

  test("Routes page shows empty state instructions", async ({ page }) => {
    await page.goto("/routes")

    await expect(
      page.getByText("Enter pickup and destination postcodes above"),
    ).toBeVisible({ timeout: 10000 })
  })
})

test.describe("Routes Navigation", () => {
  test("Sidebar has Routes link", async ({ page }) => {
    await page.goto("/")

    await expect(page.getByRole("link", { name: "Routes" })).toBeVisible()
  })

  test("Routes link navigates to routes page", async ({ page }) => {
    await page.goto("/")

    await page.getByRole("link", { name: "Routes" }).click()
    await page.waitForURL("/routes")

    await expect(page.getByText("No route planned yet")).toBeVisible({ timeout: 10000 })
  })
})
