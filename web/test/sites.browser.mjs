// Run from rent-agent/web with node --test test/sites.browser.mjs. Both real
// production entrypoints and styles run in an ephemeral browser. All files are
// intercepted from in-memory Vite output, all accounts and turns are synthetic.
import { before, after, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { chromium, expect } from '@playwright/test'

const origin = 'https://offline.invalid'
const prefix = '/api/agent/v1'
const button = (root, name) => root.getByRole('button', { name, exact:true })
const account = { id:42, username:'synthetic', roles:['TENANT'] }
let browser
before(async () => {
  browser = await chromium.launch({ headless:true, channel:process.platform === 'win32' ? 'msedge' : 'chromium' })
  console.log('Isolated two-site browser', browser.version())
})
after(async () => { await browser?.close() })

async function assets(lab) {
  const dir = new URL(lab ? '../' : '../../../enjoy-rent/frontend-user/', import.meta.url)
  const { build } = await import(new URL('node_modules/vite/dist/node/index.js',dir))
  const result = await build({ root:fileURLToPath(dir), envFile:false, logLevel:'error',
    mode:lab ? 'transit-lab' : 'production', build:{write:false} })
  const files = new Map()
  for (const file of result.output) {
    const ext = file.fileName.split('.').at(-1)
    const mime = {js:'text/javascript',css:'text/css',html:'text/html',svg:'image/svg+xml',webp:'image/webp',png:'image/png'}
    files.set('/'+file.fileName,{contentType:mime[ext] || 'application/octet-stream',
      body:file.type === 'chunk' ? file.code : file.source})
  }
  assert.ok(files.has('/index.html'))
  return files
}
for (const lab of [false,true]) test((lab ? 'lab' : 'main')+' production entry preserves old cards and enforces host controls', async t => {
  const files = await assets(lab)
  const ctx = await browser.newContext({ serviceWorkers:'block', locale:'zh-CN',
    viewport:lab ? {width:320,height:568} : {width:1392,height:912}, hasTouch:lab, isMobile:lab })
  t.after(() => ctx.close())
  const issues = [], posts = [], checks = []
  const view = { profile:'enjoyrent', sessionId:'mock', version:0, listVersion:0, filters:{}, messages:[], units:[] }
  if (!lab) await ctx.addInitScript(user => {
    if (!localStorage.getItem('enjoy-rent.tokens')) localStorage.setItem('enjoy-rent.tokens', JSON.stringify({
      user, accessToken:'offline', refreshToken:crypto.randomUUID()+'.'+'s'.repeat(43),
    }))
  },account)
  await ctx.routeWebSocket('**/*', socket => {
    socket.onMessage(raw => {
      const {type} = JSON.parse(raw)
      if (type==='AUTH') socket.send(JSON.stringify({code:0,data:{type:'AUTHENTICATED'}}))
    })
  })
  await ctx.route('**/*', route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const json = value => route.fulfill({json:value})
    if (url.origin !== origin) { issues.push('external'); return route.abort() }
    if (path==='/' || path==='/agent') return route.fulfill(files.get('/index.html'))
    if (files.has(path)) return route.fulfill(files.get(path))
    if (path==='/favicon.ico') return route.fulfill({status:204})
    if ((request.headers().authorization==='Bearer offline') === lab) issues.push('unexpected auth boundary')
    if (!lab && path==='/api/me') return json({code:0,data:account})
    if (!lab && path==='/api/me/unread-counts') return json({code:0,data:{messages:0,notifications:0}})
    if (path===prefix+'/health') return json({mode:'enjoyrent',orchestration:{enabled:true,streamFormat:'live'}})
    if (path===prefix+'/capabilities') return json({commute:lab})
    if (path===prefix+'/sessions') return json(request.method()==='GET' ? {items:[],more:false} : view)
    if (path===prefix+'/sessions/mock') return json(view)
    if (path===prefix+'/sessions/mock/check') {
      checks.push(request.postDataJSON())
      return route.fulfill({status:409,json:{detail:'房源已下架，请重新搜索。'}})
    }
    if (path!==prefix+'/sessions/mock/runs') { issues.push('unexpected endpoint'); return route.abort() }
    const req = request.postDataJSON()
    posts.push(req)
    const runId = String(posts.length).padStart(32,'0')
    const {clientMessageId,version,listVersion} = req
    const unit = { unitId:String(posts.length), revision:posts.length, monthlyRentFen:210000, area:35,
      district:'合成区', rentalMode:'WHOLE', facing:'南' }
    const card = { ...unit, propertyId:'21', name:'合成房源'+posts.length, city:'合成市', layout:'一居' }
    const text = '合成回复'+posts.length
    const pair = [{role:'user',id:clientMessageId,text:req.text},{role:'assistant',id:runId,
      responseMode:'model',text,units:[card],unitIds:[card.unitId],listVersion:listVersion+1}]
    const baseMessages = view.messages.length
    Object.assign(view,{version:version+1,listVersion:listVersion+1,lastRun:{runId},units:[card],messages:[...view.messages,...pair]})
    const frames = [
      ['progress',{message:'核验中'}],
      ['preview',{clientMessageId,version,listVersion:listVersion+1,readOnly:true,units:[unit]}],
      ['answer_delta',{clientMessageId,version,listVersion,text}],
      ['candidates',{units:[card],listVersion:listVersion+1}],
      ['completed',{baseVersion:version,baseMessages,action:'search',view:{...view,messages:pair}}],
    ]
    const body = frames.map(([type,data],i) => 'event: '+type+'\nid: '+(i+1)+'\ndata: '+
      JSON.stringify({runId,seq:i+1,type,data})+'\n\n').join('')
    return route.fulfill({body,contentType:'text/event-stream; charset=utf-8'})
  })
  const page = await ctx.newPage()
  page.on('pageerror', e => issues.push(e.name))
  await page.goto(origin+(lab ? '/' : '/agent'))
  const input = page.getByRole('textbox',{name:'找房条件'})
  const rows = page.locator('.ra-answer[data-msg]')
  await expect(input).toBeEnabled()
  for (let i=1;i<=2;i++) {
    await input.fill('合成找房'+i)
    const drafts = () => page.evaluate(() => Object.keys(sessionStorage).filter(k => k.startsWith('ra:unsent:')).length)
    assert.equal(await drafts(),lab ? 0 : 1)
    await button(page,'发送').click()
    assert.equal(await drafts(),0)
    await expect(rows).toHaveCount(i)
    const row = rows.last()
    await expect(row.locator('.ra-prose')).toHaveText('合成回复'+i)
    await expect(row.locator('.ra-name strong')).toHaveText('合成房源'+i)
    await expect(row.locator('.ra-name strong')).toBeInViewport()
    await expect(row.locator('.ra-price')).toBeInViewport()
    await expect(button(row,'预约看房')).toHaveCount(lab?0:1)
    await expect(button(row,'加入对比')).toBeEnabled()
    assert.equal(posts[i-1].streamFormat,'live')
    assert.equal(posts[i-1].listVersion,i-1)
    assert.equal(posts[i-1].version,i-1)
    assert.equal(await page.evaluate(() => JSON.stringify(sessionStorage).includes('合成')),false)
  }
  await page.reload()
  await expect(rows).toHaveCount(2)
  await expect(rows.locator('.ra-prose')).toHaveText(['合成回复1','合成回复2'])
  await expect(rows.locator('.ra-name strong')).toHaveText(['合成房源1','合成房源2'])
  await button(rows.first(),'查看详情').click()
  await expect(page.locator('.ra-error')).toContainText('下架')
  assert.deepEqual(checks,[{messageId:view.messages[1].id,unitId:'1'}])
  await button(page,'展开侧边栏').click()
  await expect(button(page,'长期偏好')).toHaveCount(lab?0:1)
  await expect(button(page,'我的订单')).toHaveCount(lab?0:1)
  await expect(button(page,'看房日历')).toHaveCount(0)
  assert.equal(posts.length,2)
  assert.deepEqual(issues,[])
})
