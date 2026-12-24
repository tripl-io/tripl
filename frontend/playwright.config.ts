import { defineConfig, devices } from '@playwright/test'

/**
 * End-to-end tests: a real browser against a running stack,
 * `compose.dev.yaml` by default (the Vite dev server on :5173 proxying the
 * API). Point E2E_BASE_URL elsewhere to walk another instance. The stack is
 * not started from here: CI brings it up first, and locally it is usually up
 * already.
 *
 * E2E_CHROMIUM uses an installed Chromium instead of Playwright's download,
 * for machines Playwright ships no browser for.
 */
const baseURL = process.env.E2E_BASE_URL ?? 'http://127.0.0.1:5173'
const executablePath = process.env.E2E_CHROMIUM || undefined
const parsedWorkers = Number.parseInt(process.env.E2E_WORKERS ?? '', 10)
const workers = Number.isFinite(parsedWorkers) && parsedWorkers > 0 ? parsedWorkers : 1

const DEMO_FAST_SPECS = [
  '**/annotations-page.spec.ts',
  '**/compatibility-mapping.spec.ts',
  '**/date-time-picker.spec.ts',
  '**/event-warehouse-sql.spec.ts',
  '**/holiday-calendar.spec.ts',
  '**/metric-compare-with-saved.spec.ts',
  '**/planned-events.spec.ts',
]
const DEMO_HISTORY_SPECS = [
  '**/demo-layout.spec.ts',
  '**/incident-reproduction.spec.ts',
]
const DEMO_MUTATING_SPECS = [
  '**/critical-flows.spec.ts',
  '**/planned-window-suggestions.spec.ts',
]
const ALL_DEMO_SPECS = [...DEMO_FAST_SPECS, ...DEMO_HISTORY_SPECS, ...DEMO_MUTATING_SPECS]
const desktopChrome = { ...devices['Desktop Chrome'], launchOptions: { executablePath } }

export default defineConfig({
  testDir: './e2e',
  // Signs up the organization owner (and optionally prebuilds the shared demo).
  globalSetup: './e2e/global-setup.ts',
  globalTeardown: './e2e/global-teardown.ts',
  // Demo specs share one stack and ordered projects; app specs opt in below.
  fullyParallel: false,
  workers,
  timeout: 180_000,
  expect: { timeout: 15_000 },
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  // A screenshot with no baseline fails in CI rather than becoming one (the
  // retry would then pass against it). Baselines are Linux Chromium's, made in
  // CI on purpose: E2E_UPDATE_SNAPSHOTS (the `update-snapshots` pull request
  // label) writes the missing and changed ones, and the job uploads them.
  updateSnapshots: process.env.E2E_UPDATE_SNAPSHOTS === 'true' ? 'changed' : process.env.CI ? 'none' : 'missing',
  // 'line' prints each failure the moment it happens, so a job cancelled at its
  // time limit still shows what failed ('list' saves them for the end).
  // 'github' annotates the run with failures and with flaky tests, which pass
  // on their retry and would otherwise show only in the job log.
  reporter: process.env.CI ? [['line'], ['github'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      testIgnore: ALL_DEMO_SPECS,
      fullyParallel: true,
      use: desktopChrome,
    },
    {
      name: 'demo-fast',
      testMatch: DEMO_FAST_SPECS,
      use: desktopChrome,
    },
    {
      name: 'demo-history',
      testMatch: DEMO_HISTORY_SPECS,
      dependencies: ['demo-fast'],
      snapshotPathTemplate: '{testDir}/{testFilePath}-snapshots/{arg}-chromium-{platform}{ext}',
      use: desktopChrome,
    },
    {
      name: 'demo-mutating',
      testMatch: DEMO_MUTATING_SPECS,
      dependencies: ['demo-history'],
      use: desktopChrome,
    },
    {
      name: 'webkit',
      testMatch: /cross-browser-smoke\.spec\.ts/,
      use: { ...devices['Desktop Safari'] },
    },
    {
      name: 'mobile',
      testMatch: /cross-browser-smoke\.spec\.ts/,
      use: { ...devices['Pixel 7'], launchOptions: { executablePath } },
    },
  ],
})
