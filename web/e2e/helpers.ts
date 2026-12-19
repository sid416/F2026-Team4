import { test as base, expect } from "@playwright/test";
import type { BrowserContext, Locator, Page } from "@playwright/test";

export { expect };

// City search and map tiles live on other servers. Blocking everything that isn't local keeps
// the tests independent of them; the website works without both. The clock is fixed so the
// trip's dates never become "in the past".
export async function isolate(context: BrowserContext) {
  await context.route(
    (url) => url.hostname !== "127.0.0.1",
    (route) => route.abort(),
  );
  await context.clock.setFixedTime(new Date("2027-03-01T12:00:00"));
}

export const test = base.extend({
  context: async ({ context }, use) => {
    await isolate(context);
    await use(context);
  },
});

export const button = (page: Page, name: string | RegExp) => page.getByRole("button", { name });

// Steps 1 and 2 of the form, ending on the Review step: Rome, Tuesday 6 and Wednesday 7 April 2027.
export async function fillForm(page: Page) {
  await page.goto("/");
  await page.getByLabel("Destination").fill("Rome, Italy");
  await page.getByLabel("Start date").fill("2027-04-06");
  await page.getByLabel("End date").fill("2027-04-07");
  await button(page, /^Next/).click();

  await expect(page.getByRole("heading", { name: "Preferences" })).toBeVisible();
  await page.getByRole("group", { name: "History" }).getByRole("radio", { name: "Love" }).check();
  await page.getByRole("group", { name: "Nightlife" }).getByRole("radio", { name: "Skip" }).check();
  await button(page, /^Next/).click();

  await expect(page.getByRole("heading", { name: "Review" })).toBeVisible();
}

export async function planTrip(page: Page) {
  await fillForm(page);
  await button(page, "Plan my trip").click();
  await expect(page.getByRole("article", { name: "Rome" })).toBeVisible();
}

export const day = (page: Page, number: number): Locator =>
  page.getByRole("region", { name: new RegExp(`^Day ${number}\\b`) });

export async function openDay(page: Page, number: number): Promise<Locator> {
  await button(page, new RegExp(`^Day ${number},`)).click();
  await expect(day(page, number)).toBeVisible();
  return day(page, number);
}

// The names of a day's stops, in order.
export async function stopNames(page: Page, number: number): Promise<string[]> {
  const stops = (await openDay(page, number)).getByRole("heading", { level: 4 });
  await expect(stops.first()).toBeVisible();
  return stops.allTextContents();
}
