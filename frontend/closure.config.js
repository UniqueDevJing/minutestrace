import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
const runtime = path.resolve('../backend/tests/.browser-runtime')
process.env.MINUTESTRACE_DATABASE_URL = `sqlite:///${runtime.replaceAll('\\','/')}/browser.db`
process.env.MINUTESTRACE_STORAGE_DIR = `${runtime}/uploads`
process.env.MINUTESTRACE_LLM_API_KEY = ''
process.env.MINUTESTRACE_DEMO_PASSWORD = 'demo123456'
process.env.MINUTESTRACE_API_TARGET = 'http://127.0.0.1:8017'
export default defineConfig({testDir:'./closure-e2e',timeout:90000,workers:1,
  use:{baseURL:'http://127.0.0.1:5177/minutestrace/',trace:'retain-on-failure'},
  webServer:[
    {command:'python -m uvicorn app.main:app --host 127.0.0.1 --port 8017',cwd:'../backend',url:'http://127.0.0.1:8017/health',reuseExistingServer:false},
    {command:'npm run dev -- --host 127.0.0.1 --port 5177',url:'http://127.0.0.1:5177/minutestrace/login',reuseExistingServer:false}],
  projects:[{name:'desktop',use:{...devices['Desktop Chrome']}},{name:'mobile',use:{...devices['iPhone 13'],browserName:'chromium'}}]
})
