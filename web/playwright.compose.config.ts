import {defineConfig} from '@playwright/test'

const port = process.env.RENT_DEMO_TEST_PORT ?? '8018'
if (!['8018', '24618'].includes(port)) throw new Error('Unexpected local demo port')

// Deliberately separate from the isolated TestClient/Playwright suite.
export default defineConfig({
  testDir: './e2e', testMatch: 'compose.standalone.ts', workers: 1, retries: 0, reporter: 'list',
  expect: {timeout: 12000},
  use: {
    baseURL: 'http://127.0.0.1:' + port,
    headless: true, channel: process.platform==='win32'?'msedge':'chromium',
    viewport: {width:1440, height:900}, locale:'zh-CN', trace:'off', video:'off'
  }
})
