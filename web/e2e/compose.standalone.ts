import {test,expect} from '@playwright/test'
import {mkdirSync,writeFileSync} from 'node:fs'
import {resolve} from 'node:path'
import type {View} from '../src/api'

import {start,cards,button,receipt,slots} from './chat'

const prefix='/api/agent/v1'
test('Docker • real browser, Nginx SSE, live evidence, draft recovery and withdrawal',async({page,baseURL})=>{
  test.setTimeout(60000)
  const port = process.env.RENT_DEMO_TEST_PORT ?? '8018'
  expect(['8018','24618']).toContain(port)
  expect(baseURL).toBe('http://127.0.0.1:' + port)
  const tag = process.env.RENT_DEMO_RUN ?? ('run-' + Date.now().toString())
  expect(tag).toMatch(/^(?:run-[0-9]{13}|demo-[a-f0-9]{12})$/)
  const output = resolve('..','runtime','compose-checks',tag)
  mkdirSync(output,{recursive:true})
  const health=await (await page.request.get(prefix+'/health',{maxRedirects:0})).json()
  expect(health).toMatchObject({
    service:'RentAgent', mode:'demo', storage:'mysql', cache:'redis', vectors:'offline',
    parser:'local', mcp:'stdio', langfuse:false, index:{degraded:[]}
  })
  const spec=await (await page.request.get('/openapi.json')).json()
  expect(spec.paths[prefix+'/sessions/{sid}/runs'].post.responses['200'].content).toHaveProperty('text/event-stream')
  const paths=new Set<string>()
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.on('request',request=>paths.add(new URL(request.url()).origin))
  const runResponse=page.waitForResponse(res=>res.url().endsWith('/runs'))
  const root=await page.goto('/')
  expect(root?.headers()['content-security-policy']).toContain("frame-ancestors 'none'")
  await start(page,false)
  const response=await runResponse
  expect(response.headers()['content-type']).toContain('text/event-stream')
  const url=response.url().slice(0,-5)
  expect(new URL(url).origin).toBe(baseURL)
  expect(new URL(url).pathname).toMatch(/^\/api\/agent\/v1\/sessions\/[a-f0-9]+$/)
  expect(new URL(url).search + new URL(url).hash).toBe('')
  const snapshot=async()=>await (await page.request.get(url)).json() as View
  const view=await snapshot()
  const run=view.lastRun!
  expect(run.degraded).toEqual([])
  expect(run.usage.calls).toBe(0)
  expect(run.retrieval).toMatchObject({keywordBackend:'mysql-ngram',vectorBackend:'cosine/local-hash'})
  expect(run.tools.some(t=>t.name==='check_units')).toBe(true)
  await page.screenshot({path:resolve(output,'compose-desktop.png')})
  const input=page.getByRole('textbox',{name:'找房条件'})
  await input.fill('上限改为3200，比较前两套')
  await input.press('Enter')
  await expect(page.locator('.ra-compare')).toContainText('闻溪庭')
  await expect(page.locator('.ra-compare')).toContainText('清川公寓')
  await button(cards(page).first(),'预约看房').click()
  await slots(page).last().click()
  await page.getByText('预览申请').click()
  await expect(page.getByText('核对预约信息')).toBeVisible()
  const pending=await snapshot()
  expect(pending.booking).toBeNull()
  expect(Boolean(pending.draft?.requestId)).toBe(true)
  expect((await (await page.request.get(url+'/calendar')).json()).bookings).toHaveLength(0)
  await page.reload()
  await page.getByText('确认申请').click()
  const dialog=page.getByRole('dialog')
  await expect(receipt(page)).toContainText('待房东确认')
  await page.getByRole('button',{name:'看房日历'}).click()
  await dialog.getByRole('button',{name:'撤回申请'}).click()
  await page.getByRole('button',{name:'确认撤回'}).click()
  await expect(page.locator('.booking-state')).toContainText('已撤回')
  const final=await snapshot()
  expect(final.booking?.status).toBe('WITHDRAWN')
  expect(final.booking?.requestId===pending.draft!.requestId).toBe(true)
  expect([...paths]).toEqual([baseURL])
  expect(errors).toEqual([])
  const result={time:new Date().toISOString(), health, paths:Object.keys(spec.paths).length,
    entry:'Nginx', contentType:response.headers()['content-type'], runId:run.runId,
    units:view.units.map(u=>u.unitId),retrieval:run.retrieval, cloudCalls:run.usage.calls,
    bookingSteps:['empty calendar','reloaded draft','REQUESTED','WITHDRAWN'], originCount:paths.size,
    jsErrors:errors.length}
  writeFileSync(resolve(output,'compose-browser.json'),JSON.stringify(result,null,2)+'\n')
})
