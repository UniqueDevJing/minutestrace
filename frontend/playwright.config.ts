import { defineConfig, devices } from '@playwright/test'

// The API server runs on the project's own interpreter, which is not
// always the one that happens to be first on PATH.
const pythonBin = process.env.PYTHON_BIN || 'python'
// The ports are configurable because a machine may already reserve the
// default ones (Windows hands out dynamic ranges that block binds).
const apiPort = process.env.API_PORT || '8000'
const webPort = process.env.WEB_PORT || '5173'

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  use: {
    baseURL: process.env.BASE_URL || `http://127.0.0.1:${webPort}/minutestrace/`,
    trace: 'retain-on-failure',
    /*
     * The interface follows the browser language, so a run on an English
     * machine would render an English interface and every assertion in the
     * suite would look for words that are not there.  Pinning the locale
     * makes the run reproducible: the same text appears in Chinese on every
     * machine, and the specs that check the language switch itself move the
     * locale explicitly.
     */
    locale: 'zh-CN',
  },
  webServer: [
    {
      command: `"${pythonBin}" -m uvicorn app.main:app --host 127.0.0.1 --port ${apiPort}`,
      cwd: '../backend',
      url: `http://127.0.0.1:${apiPort}/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
    {
      command: `npm run dev -- --host 127.0.0.1 --port ${webPort}`,
      url: `http://127.0.0.1:${webPort}/minutestrace/login`,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] } },
    { name: 'mobile', use: { ...devices['iPhone 13'], browserName: 'chromium' } },
  ],
})
