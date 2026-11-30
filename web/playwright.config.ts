import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  use: {
    baseURL: process.env.PREFLIGHT_E2E_URL || "http://127.0.0.1:8080",
    headless: true,
    channel: process.env.PREFLIGHT_BROWSER_CHANNEL || undefined,
    trace: "retain-on-failure",
  },
  workers: 1,
});
