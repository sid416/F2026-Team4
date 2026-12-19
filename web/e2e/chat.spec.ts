import { button, expect, openDay, planTrip, stopNames, test } from "./helpers";
import type { Page } from "@playwright/test";

async function say(page: Page, message: string) {
  const chat = page.getByRole("region", { name: "Change this trip" });
  await chat.getByRole("textbox").fill(message);
  await chat.getByRole("button", { name: "Change trip" }).click();
  return chat;
}

test("make a day lighter by chat, keep it light, and undo it", async ({ page }) => {
  await planTrip(page);
  const day1 = await stopNames(page, 1);
  const day2 = await stopNames(page, 2);

  const chat = await say(page, "Day 2 is too tiring");
  await expect(chat.getByRole("status")).toContainText("Day 2: removed ");
  const lighter = await stopNames(page, 2);
  expect(lighter.length).toBeLessThan(day2.length);
  expect(day2).toEqual(expect.arrayContaining(lighter));
  expect(await stopNames(page, 1)).toEqual(day1);

  const light = `Day 2 kept light, ${lighter.length} stops max`;
  await expect((await openDay(page, 2)).getByText(light)).toBeVisible();

  await button(page, "Undo this change").click();
  await expect(chat.getByRole("status")).toContainText("back to how it was");
  expect(await stopNames(page, 2)).toEqual(day2);
  await expect(page.getByText(light)).toHaveCount(0);

  // Lighter again, then let the day fill up again.
  await say(page, "Day 2 is too tiring");
  await (await openDay(page, 2)).getByRole("button", { name: "Stop keeping Day 2 light" }).click();
  await expect(page.getByText(light)).toHaveCount(0);
  expect((await stopNames(page, 2)).length).toBeGreaterThan(lighter.length);
  await expect(button(page, "Undo this change")).toHaveCount(0);
});

test("a message that isn't a change leaves the trip alone", async ({ page }) => {
  await planTrip(page);
  const day1 = await stopNames(page, 1);
  const chat = await say(page, "Sing me a song");

  await expect(chat.getByRole("status")).toContainText("nothing changed");
  await expect(page.getByText("Sure, I did something!")).toHaveCount(0);
  expect(await stopNames(page, 1)).toEqual(day1);
});
