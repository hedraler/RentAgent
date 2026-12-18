import {defineConfig} from '@playwright/test'

// Deliberately separate from the isolated TestClient/Playwright suite.
export default defineConfig({
  testDir: './e2e', testMatch: 'compose.standalone.ts', workers: 1, retries: 0, reporter: 'list',
  expect: {timeout: 12000},
  use: {
    baseURL: 'http://127.0.0.1:8018',
    headless: true, channel: process.platform==='win32'?'msedge':'chromium',
    viewport: {width:1440, height:900}, locale:'zh-CN', trace:'off', video:'off'
  }
})

