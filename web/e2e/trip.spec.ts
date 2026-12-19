import { button, day, expect, fillForm, isolate, openDay, planTrip, stopNames, test } from "./helpers";

test("plan a trip with the 3-step form and see its days, stops and reasons", async ({ page }) => {
  await fillForm(page);
  const form = page.getByRole("form", { name: "Plan a trip" });
  await expect(form.getByRole("region", { name: "Trip" })).toContainText("Rome, Italy");
  await expect(form.getByRole("region", { name: "Trip" })).toContainText("Apr 6");
  await expect(form.getByRole("region", { name: "Preferences" })).toContainText("History");

  await button(page, "Plan my trip").click();
  await expect(page.getByRole("article", { name: "Rome" })).toBeVisible();

  const names = [...(await stopNames(page, 1)), ...(await stopNames(page, 2))];
  expect(names).toContain("Colosseo");
  expect(new Set(names).size).toBe(names.length);

  for (const number of [1, 2]) {
    const stops = await stopNames(page, number);
    expect(stops.length).toBeGreaterThan(2);
    for (const name of stops) {
      const reasons = day(page, number).getByRole("list", { name: `Why ${name} is in the plan`, exact: true });
      await expect(reasons.getByRole("listitem").first()).toHaveText(/\w/);
    }
  }
});

test("remove a stop and re-plan only its day", async ({ page }) => {
  await planTrip(page);
  const otherDay = await stopNames(page, 2);
  const [removed, ...kept] = await stopNames(page, 1);

  await button(page, `Remove ${removed}`).click();
  await expect(page.getByText("1 place marked for removal.")).toBeVisible();
  await button(page, "Re-plan trip").click();

  await expect(page.getByText(`Removed ${removed} and re-planned the trip.`)).toBeVisible();
  const after = await stopNames(page, 1);
  expect(after).not.toContain(removed);
  expect(after).toEqual(expect.arrayContaining(kept));
  expect(await stopNames(page, 2)).toEqual(otherDay);
});

test("swap a stop for a suggested place", async ({ page }) => {
  await planTrip(page);
  const otherDay = await stopNames(page, 2);
  const old = (await stopNames(page, 1))[0];

  await button(page, `Swap ${old} for another place`).click();
  const ideas = page.getByRole("region", { name: `Instead of ${old}` });
  const choose = ideas.getByRole("button", { name: /^Use / }).first();
  const label = (await choose.getAttribute("aria-label")) ?? "";
  const chosen = label.slice("Use ".length, label.indexOf(` instead of ${old}`));
  await choose.click();

  await expect(page.getByText(`Swapped ${old} for ${chosen}.`)).toBeVisible();
  const after = await stopNames(page, 1);
  expect(after).toContain(chosen);
  expect(after).not.toContain(old);
  expect(await stopNames(page, 2)).toEqual(otherDay);
});

test("a share link opens the same plan, read only, for someone else", async ({ page, browser }) => {
  await planTrip(page);
  const planned = [await stopNames(page, 1), await stopNames(page, 2)];
  await button(page, "Share").click();
  await expect(button(page, "Link copied")).toBeVisible();
  const link = await page.evaluate(() => navigator.clipboard.readText());

  // A new context shares no cookies, storage or page state with the first one.
  const visitor = await browser.newContext();
  await isolate(visitor);
  const shared = await visitor.newPage();
  await shared.goto(link);

  await expect(shared.getByText("A shared trip.")).toBeVisible();
  expect([await stopNames(shared, 1), await stopNames(shared, 2)]).toEqual(planned);
  await expect(button(shared, /^(Remove|Swap|Re-plan|Add a place)/)).toHaveCount(0);
  await visitor.close();
});

test("a friendly error with Try again when the API is down", async ({ page }) => {
  await fillForm(page);
  const planUrl = "http://127.0.0.1:8010/plan";
  await page.route(planUrl, (route) => route.abort("connectionrefused"));
  await button(page, "Plan my trip").click();

  const error = page.getByRole("alert");
  await expect(error).toContainText("Couldn't reach the Wanderwise server.");
  await expect(error).not.toContainText("Failed to fetch");

  // The API is back: the same request goes through without filling in the form again.
  await page.unroute(planUrl);
  await error.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("article", { name: "Rome" })).toBeVisible();
  await expect(error).toHaveCount(0);
  await openDay(page, 1);
});
