import {defineConfig} from '@playwright/test'

// Billable by explicit opt-in only. No webServer fallback or remote host override.
if (process.env.RENT_VIDEO !== 'cloud-record' && process.env.RENT_VIDEO !== 'cloud-rehearse') {
  throw new Error('Set RENT_VIDEO=cloud-record or cloud-rehearse for the local metered walkthrough.')
}

export default defineConfig({
  testDir: './e2e', testMatch: 'video.spec.ts', workers: 1, retries: 0, reporter: 'list',
  expect: {timeout: 35000},
  use: {
    baseURL: 'http://127.0.0.1:18038',
    headless: true, channel: process.platform==='win32'?'msedge':'chromium',
    viewport: {width:1440, height:972}, locale:'zh-CN', trace:'off', video:'off'
  }
})

