import { defineConfig } from '@playwright/test'

const isolated = Boolean(process.env.SHIFTLENS_API_TARGET)
const port = isolated ? 4174 : 4173
const baseURL = `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: 'tests',
  use: { baseURL, channel: 'msedge', viewport: { width: 1440, height: 960 } },
  workers: 1,
  webServer: [{
    command: `npm run dev -- --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL,
    reuseExistingServer: !isolated,
    env: { VITE_AI_ANALYSIS_ENABLED: 'false' },
  }, {
    command: 'npm run dev -- --host 127.0.0.1 --port 4175 --strictPort',
    url: 'http://127.0.0.1:4175',
    env: { VITE_AI_ANALYSIS_ENABLED: 'true' },
  }],
})
