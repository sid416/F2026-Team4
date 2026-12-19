import { tmpdir } from "node:os";
import { join } from "node:path";

import { defineConfig, devices } from "@playwright/test";

// End-to-end tests: the real website and the real API, started and stopped by Playwright.
// The ports differ from the usual 5173 and 8000, so servers you already have running are
// never used or disturbed.
const WEB = "http://127.0.0.1:5183";
const API = "http://127.0.0.1:8010";

export default defineConfig({
  testDir: "e2e",
  forbidOnly: Boolean(process.env.CI),
  // No retries: the plans are the same every time, so a test that fails once is a real problem.
  retries: 0,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: WEB,
    locale: "en-US",
    permissions: ["clipboard-read", "clipboard-write"],
    // Kept only for a test that fails. Don't pass --trace on the command line: it overrides this.
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "uv run uvicorn api.main:app --host 127.0.0.1 --port 8010",
      cwd: "..",
      url: `${API}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        // Nothing here may use the outside network.
        WANDERWISE_WEATHER: "0",
        WANDERWISE_ROUTING: "0",
        WANDERWISE_LIVE_INGEST: "0",
        WANDERWISE_EXTRA_CITIES: "",
        // Test trips go to a temporary file, never to your own trips or to Postgres.
        DATABASE_URL: "",
        WANDERWISE_DB: join(tmpdir(), `wanderwise-e2e-${process.pid}.db`),
      },
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5183 --strictPort",
      url: WEB,
      reuseExistingServer: false,
      timeout: 120_000,
      env: { VITE_API_BASE: API },
    },
  ],
});
