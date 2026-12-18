import { defineConfig } from '@playwright/test'
import { resolve } from 'node:path'

const baseURL = 'http://127.0.0.1:18018'
export default defineConfig({
  testDir:'./e2e', workers:1, reporter:'list',
  use:{baseURL, headless:true, channel:process.platform==='win32'?'msedge':'chromium',
    viewport:{width:1440,height:900}, locale:'zh-CN', screenshot:'only-on-failure'},
  webServer:{
    cwd:resolve(process.cwd(),'..'),
    command: process.platform==='win32' ? '.venv\\Scripts\\python.exe -m tests.ui_server' : '.venv/bin/python -m tests.ui_server',
    url:baseURL+'/api/agent/v1/health', reuseExistingServer:false,
    timeout:35000
  }
})
