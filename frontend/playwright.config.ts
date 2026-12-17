import { defineConfig, devices } from '@playwright/test'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'

// The API server runs on the project's own interpreter, which is not
// always the one that happens to be first on PATH: a machine can have
// several Pythons installed and the first one usually misses the backend
// dependencies, which makes the browser suite fail before the first test.
// Prefer the repository virtualenv whenever it exists, and only fall back
// to PATH when there is none.
function findRepositoryPython(): string | null {
  const suffix = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
  let directory = process.cwd()
  for (let depth = 0; depth < 5; depth += 1) {
    const candidate = resolve(directory, suffix)
    if (existsSync(candidate)) return candidate
    const parent = resolve(directory, '..')
    if (parent === directory) break
    directory = parent
  }
  return null
}

const pythonBin = process.env.PYTHON_BIN || findRepositoryPython() || 'python'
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
      // The API server starts outside pytest, so it does not inherit the
      // test fixtures.  Give it an explicit secret: the built-in default is
      // shorter than HMAC-SHA256 wants, which makes every token emit a
      // warning, and the production rule requires at least 32 characters.
      env: {
        MINUTESTRACE_JWT_SECRET:
          process.env.MINUTESTRACE_JWT_SECRET || 'e2e-secret-with-enough-entropy-0123456789',
      },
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
