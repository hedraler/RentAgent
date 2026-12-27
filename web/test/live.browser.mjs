// npm run test:live. An in-memory Vite build, ephemeral Edge profile and a
// synthetic origin. No dev server, credentials, database or outgoing requests.
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { build } from 'vite'
import vue from '@vitejs/plugin-vue'
import { chromium, expect } from '@playwright/test'

const origin = 'http://127.0.0.1:18744'
const initial = 'tenant-a'
const header = '已核实第一套的月租。'
const tail = '\n第二套面积更大。'
const preview = [1, 2, 3].map(n => ({
  unitId: String(100 + n), revision: n, monthlyRentFen: 201000 + 10000 * n, area: n * 3 + 33,
  rentalMode: n === 3 ? 'ROOM' : 'WHOLE', district: '合成区', facing: '南',
}))
const homes = preview.map((unit, i) => ({
  ...unit, name: '模拟房源' + (i + 1), propertyId: String(i + 1), city: '合成市',
  sourceRef: '虚构库存', publicDescription: '', layout: '开间', bath: null, petPolicy: 'UNKNOWN',
}))
const pageHtml = '<!doctype html><html lang="zh-CN"><meta charset="UTF-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<link rel="stylesheet" href="/style.css"><div id="app"></div><script type="module" src="/app.js"></script></html>'
const files = new Map([['/', { contentType: 'text/html; charset=utf-8', body: pageHtml }]])
let browser
before(async () => {
  const bundle = await build({
    configFile: false, envFile: false, plugins: [vue()], logLevel: 'error',
    build: { write: false, rollupOptions: { input: resolve('test/live-host.mjs') } },
  })
  for (const file of bundle.output) {
    if (file.type === 'chunk') files.set('/app.js', { contentType: 'text/javascript', body: file.code })
    else if (file.fileName.endsWith('.css')) files.set('/style.css', { contentType: 'text/css', body: file.source })
  }
  assert.equal(files.size, 3)
  browser = await chromium.launch({ headless: true, channel: process.platform === 'win32' ? 'msedge' : 'chromium' })
  console.log('Offline browser', browser.version())
})
after(async () => { await browser?.close() })

function installTransport({ sid, laboratory, allowDrafts }) {
  window.laboratory = laboratory
  window.allowDrafts = allowDrafts
  if (sid) sessionStorage.setItem('ra:tenant-a:enjoyrent', sid)
  window.aborted = []
  window.renders = []
  new MutationObserver(() => {
    const content = [...document.querySelectorAll('.ra-answer .ra-prose')].map(n => n.textContent)
    if (content.length) window.renders.push(content)
  }).observe(document, { subtree: true, childList: true, characterData: true })
  window.mockRequest = async (account, path, options) => {
    const { signal, method, body } = options
    const res = await window.mockReply({ account, path, method, body: body && JSON.parse(body) })
    if (res.hold || res.stream) {
      signal.addEventListener('abort', () => window.aborted.push(res.hold || 'stream'), { once: true })
      signal.throwIfAborted()
      if (res.hold) {
        window.holding = res.hold
        return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }))
      }
      return new Response(new ReadableStream({
        start(controller) {
          window.wire = {
            id: res.stream,
            push(packets, close) {
              if (packets.length) {
                const data = packets.map(p => 'event: ' + p.type + '\nid: ' + p.seq + '\ndata: ' + JSON.stringify(p) + '\n\n').join('')
                controller.enqueue(new TextEncoder().encode(data))
              }
              if (close) controller.close()
            },
          }
        },
        cancel() { window.readerReleased = true },
      }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    return Response.json(res.json, { status: res.status || 200 })
  }
}

const blank = sessionId => ({
  sessionId, version: 0, listVersion: 0, profile: 'enjoyrent', messages: [], units: [], filters: {},
})
const seed = (sid, text) => ({
  ...blank(sid), version: 1,
  messages: [{ id: sid + '-q', role: 'user', text: '旧问题' }, { id: sid + '-a', role: 'assistant', text }],
})
async function fixture(t, { protocol = 'live', viewport = { width: 1392, height: 912 }, laboratory = false, allowDrafts = false } = {}) {
  const mobile = viewport.width < 760
  const context = await browser.newContext({
    viewport, locale: 'zh-CN', serviceWorkers: 'block', reducedMotion: 'reduce',
    hasTouch: mobile, isMobile: mobile,
  })
  const state = {
    runs: [], reads: [], stops: [], created: 0, checks: [], errors: [], hold: '', failRead: false,
    pending: 0, sessions: { main: blank('main'), other: seed('other', '另一会话的回答') },
  }
  t.after(async () => {
    await context.close()
    assert.deepEqual(state.errors, [])
  })
  await context.route('**/*', route => {
    const url = new URL(route.request().url())
    const response = url.origin === origin && files.get(url.pathname)
    if (response) return route.fulfill(response)
    state.errors.push('unexpected network')
    return route.abort()
  })
  await context.exposeFunction('mockReply', ({ account, path, method, body }) => {
    const url = new URL(path, origin)
    const parts = url.pathname.replace('/api/agent/v1/', '').split('/')
    if (parts[0] === 'health') return { json: {
      mode: 'enjoyrent', parser: 'qwen',
      ...(protocol === 'v1' ? {} : { orchestration: { enabled: true, ...(protocol === 'live' && { streamFormat: 'live' }) } }),
    } }
    if (parts[0] === 'capabilities') return { json: { commute: false } }
    const booking = state.booking?.(parts.join('/'), method, body)
    if (booking) return booking
    if (parts[0] !== 'sessions') {
      state.errors.push('unexpected endpoint')
      return { status: 404, json: {} }
    }
    const [, sid, action, command] = parts
    if (!sid && method === 'POST') {
      state.created++
      if (state.hold === 'create') return { hold: 'create' }
      const key = account === initial ? (state.created === 1 ? 'main' : 'new-' + state.created) : 'tenant-b'
      return { json: state.sessions[key] = blank(key) }
    }
    if (!sid) return { json: { more: false, items: Object.keys(state.sessions).map(sessionId => ({ sessionId, title: sessionId })) } }
    if (!state.sessions[sid] || (account === initial) === (sid === 'tenant-b')) {
      state.errors.push('cross-account read')
      return { status: 403, json: {} }
    }
    if (action === 'runs' && !command && body?.command === 'stop') {
      const match = state.runs.find(r => r.id === body.runId && r.sid === sid && r.body.clientMessageId === body.clientMessageId)
      if (!match || method !== 'POST' || Object.keys(body).length !== 3) state.errors.push('wrong stop')
      state.stops.push({ sid, body })
      if (state.failStop) return { status: 503, json: { detail: '模拟停止回执丢失' } }
      return { json: { stopped: !!match && !match.committed } }
    }
    if (action === 'runs' && !command && !body?.command) {
      const id = (state.runs.length + 1).toString(16).padStart(32, '0')
      state.runs.push({ id, sid, body, seq: 0, base: state.sessions[sid] })
      if (state.hold === 'headers') return { hold: 'headers' }
      return { stream: id }
    }
    if (action === 'check') {
      state.checks.push(body)
      return { status: 409, json: { detail: '房源已下架、出租或调价，请重新搜索。' } }
    }
    if (action || method !== 'GET') {
      state.errors.push('unexpected action')
      return { status: 405, json: {} }
    }
    const id = url.searchParams.get('pending')
    state.reads.push({ sid, id })
    if (state.failRead) return { status: 503, json: { detail: '模拟暂不可用' } }
    return { json: { ...state.sessions[sid], ...(id ? { pendingRun: state.pending-- > 0 } : {}) } }
  })
  const tab = async (sid = '') => {
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    page.on('pageerror', error => state.errors.push(error.name))
    await page.addInitScript(installTransport, { sid, laboratory, allowDrafts })
    await page.goto(origin + '/')
    await expect(field(page)).toBeEnabled()
    return page
  }
  return { state, tab, page: await tab() }
}

const button = (page, name) => page.getByRole('button', { name, exact: true })
const field = page => page.locator('textarea[aria-label="找房条件"]')
const prose = page => page.locator('.ra-answer .ra-prose:not(.ra-after)')
const answers = page => page.locator('.ra-answer[data-msg]')
const previewCards = page => page.locator('[data-readonly-card]')
const pendingKey = 'ra:tenant-a:enjoyrent:pending:main'
const marker = page => page.evaluate(k => sessionStorage.getItem(k), pendingKey)
async function send(page, state, text = '测试找房', retry) {
  const count = state.runs.length
  if (retry) await button(page, retry).click()
  else {
    await field(page).fill(text)
    await button(page, '发送').click()
  }
  await expect.poll(() => state.runs.length).toBe(count + 1)
  const run = state.runs.at(-1)
  if (state.hold !== 'headers') await page.waitForFunction(id => window.wire?.id === id, run.id)
  return run
}
const packet = (run, type, data) => ({ type, seq: ++run.seq, runId: run.id, data })
const binding = ({ body }) => ({ clientMessageId: body.clientMessageId, version: body.version, listVersion: body.listVersion })
const waiting = run => packet(run, 'progress', { message: '正在整理找房条件' })
const cards = run => packet(run, 'preview', { ...binding(run), listVersion: run.body.listVersion + 1, readOnly: true, units: preview })
const textFrame = (run, text) => packet(run, 'answer_delta', { ...binding(run), text })
async function emit(page, packets, close = false) {
  await page.evaluate(({ packets, close }) => window.wire.push(packets, close), { packets, close })
}
function commit(state, run, text = header + tail, { withCards = true, legacy = false, degraded = false } = {}) {
  const question = { role: 'user', id: run.body.clientMessageId, text: run.body.text }
  const listVersion = run.base.listVersion + Number(withCards)
  const answer = {
    role: 'assistant', id: run.id, text,
    ...(legacy ? { after: '旧版追问' } : { responseMode: degraded ? 'degraded' : 'model' }),
    ...(withCards && { units: homes, unitIds: homes.map(u => u.unitId), listVersion }),
  }
  const view = {
    ...run.base, version: run.base.version + 1, listVersion, units: withCards ? homes : run.base.units,
    messages: [...run.base.messages, question, answer], lastRun: { runId: run.id },
  }
  run.committed = true
  state.sessions[run.sid] = view
  const incremental = !!run.body.streamFormat
  return packet(run, 'completed', {
    view: incremental ? { ...view, messages: [question, answer] } : view,
    action: withCards ? 'search' : 'explain',
    ...(incremental && { baseVersion: run.base.version, baseMessages: run.base.messages.length }),
  })
}
async function startPreview(page, state) {
  const run = await send(page, state)
  assert.equal(run.body.streamFormat, 'live')
  const progress = waiting(run)
  const pre = cards(run)
  await emit(page, [progress, pre, pre])
  await expect(previewCards(page)).toHaveCount(3)
  return run
}
async function noPartial(page) {
  await expect(page.locator('[data-preview],.ra-answer:not([data-msg]),.ra-working')).toHaveCount(0)
  await expect(button(page, '停止生成')).toHaveCount(0)
}

async function openSecondWindow(t, status, loseConfirmation = false) {
  const { state, tab } = await fixture(t, { viewport: { width: 320, height: 640 } })
  const slot = '2030-01-02T10:00'
  const card = i => ({
    ...homes[i], slot: slot + ':00+08:00', expiresAt: '2030-01-03T00:00:00Z', feeFen: 0,
    draftId: 'draft-' + i, requestId: 'request-' + i, operationId: 'op-' + i,
  })
  const operation = (i, status) => ({ operationId: 'op-' + i, status, booking: null, retryable: status === 'VERIFYING' })
  const view = state.sessions.main = {
    ...blank('main'), version: 4, draft: card(0), bookingOperation: operation(0, status),
    messages: [
      { id: 'first', role: 'assistant', text: '', preview: card(0) },
      { id: 'other', role: 'assistant', text: '', visit: homes[1] },
    ],
  }
  const calls = []
  state.booking = (path, method, body) => {
    if (method === 'GET' && path === 'sessions/main/slots/102')
      return { json: { simulated: false, earliest: '2030-01-01T00:00:00Z', latest: '2030-01-04T00:00:00Z' } }
    if (method === 'POST' && path === 'sessions/main/drafts') {
      calls.push(body)
      view.version++
      view.draft = card(1)
      view.bookingOperation = operation(1, 'WAITING')
      view.messages.push({ id: 'second', role: 'assistant', text: '', preview: card(1) })
      return { json: view }
    }
    if (method === 'POST' && path === 'booking-drafts/draft-0/confirm' && loseConfirmation) {
      calls.push('confirm')
      return { status: 503, json: {} }
    }
    if (method === 'GET' && path === 'booking-operations/op-0') {
      calls.push('lookup')
      if (loseConfirmation && calls.length === 2) return { status: 503, json: {} }
      return { json: operation(0, 'WAITING') }
    }
  }
  const page = await tab('main')
  await page.getByLabel('看房时间（北京时间）').fill(slot)
  return { page, calls, preview: button(page, '预览申请') }
}

test('opening another window keeps the old card and warns before a voluntary replacement', async t => {
  const { page, calls, preview } = await openSecondWindow(t, 'WAITING')
  await expect(button(page, '确认申请')).toBeEnabled()
  await expect(page.getByText('继续预览会替换上一张确认卡，不会提交申请。')).toBeVisible()
  assert.deepEqual(calls, [])
  await preview.click()
  await expect(page.getByText('此确认卡已失效')).toBeVisible()
  await expect(button(page, '确认申请')).toHaveCount(1)
  await expect(answers(page).last()).toContainText(homes[1].name)
  assert.deepEqual(calls, [{ unitId: '102', messageId: 'other', version: 4, slot: '2030-01-02T10:00:00+08:00' }])
})

for (const state of ['SUBMITTING', 'VERIFYING', 'lost confirmation and lookup']) {
  test('another window cannot replace an unresolved application: ' + state, async t => {
    const lost = state.startsWith('lost')
    const { page, calls, preview } = await openSecondWindow(t, lost ? 'WAITING' : state, lost)
    if (lost) await button(page, '确认申请').click()
    await expect(page.getByText('上次申请的结果还在核对中，请先在原确认卡上查询进度。')).toBeVisible()
    await expect(preview).toBeDisabled()
    await expect(button(page, '放弃申请')).toHaveCount(0)
    await expect(button(page, '按原号重试')).toHaveCount(state === 'VERIFYING' ? 1 : 0)
    await page.locator('.ra-appointment form').evaluate(form => form.requestSubmit())
    await button(page, '查询进度').click()
    await expect(preview).toBeEnabled()
    await expect(button(page, '确认申请')).toBeEnabled()
    assert.deepEqual(calls, lost ? ['confirm', 'lookup', 'lookup'] : ['lookup'])
  })
}

test('live Edge shows only read-only previews, then the exact trusted answer and verified cards once', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  assert.equal(await marker(page), run.body.clientMessageId)
  await expect(page.locator('[data-preview] :is(button,a,input,summary,select,[tabindex],[contenteditable])')).toHaveCount(0)
  await expect(page.locator('.ra-card,.ra-prose')).toHaveCount(0)
  await expect(previewCards(page).first()).toContainText('2,110')
  await previewCards(page).first().click()
  assert.equal(state.checks.length, 0)
  const first = textFrame(run, header)
  await emit(page, [first, first])
  await expect(prose(page)).toHaveText(header)
  await expect(answers(page)).toHaveCount(0)
  const saved = await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]))
  for (const text of [header, run.body.text, '合成区', 'mockReply', 'monthlyRentFen']) assert.ok(!saved.includes(text))
  await emit(page, [textFrame(run, tail)])
  await expect(prose(page)).toHaveText(header + tail)
  await emit(page, [commit(state, run)], true)
  await noPartial(page)
  await expect(answers(page)).toHaveCount(1)
  await expect(page.locator('.ra-card')).toHaveCount(3)
  assert.equal(await prose(page).textContent(), header + tail)
  assert.equal(await marker(page), null)
  assert.equal(state.reads.length, 0)
  assert.ok(await page.evaluate(() => window.renders.every(r => r.length === 1)))
  await button(page, '查看详情').first().click()
  await expect(page.getByRole('alert')).toContainText('下架')
  assert.deepEqual(state.checks, [{ messageId: run.id, unitId: homes[0].unitId }])
  await page.reload()
  await expect(answers(page)).toHaveCount(1)
  assert.equal(await prose(page).textContent(), header + tail)
  assert.equal(state.runs.length, 1)
})

for (const [width, height] of [[390, 844], [320, 568], [667, 375]]) {
  test('live Edge at ' + width + 'x' + height + ' keeps prose and stop in the viewport', async t => {
    const { page, state } = await fixture(t, { viewport: { width, height }, laboratory: width === 390 })
    const run = await startPreview(page, state)
    await expect(previewCards(page).first()).toBeInViewport()
    await emit(page, [textFrame(run, header)])
    await expect(prose(page)).toBeInViewport({ ratio: 0.95 })
    await expect(button(page, '停止生成')).toBeInViewport({ ratio: 1 })
    const overflow = await page.evaluate(() => [...document.querySelectorAll('html,.ra-main,.ra-feed,.ra-stream,.ra-preview-list,[data-readonly-card],.ra-dock')]
      .some(el => el.scrollWidth > el.clientWidth + 1))
    assert.equal(overflow, false)
    if (process.env.RENT_M74_VISUAL === '1') {
      await page.screenshot({ path: resolve('../../M74/evidence/web-preview-' + width + '.png') })
    }
    await button(page, '停止生成').tap()
    await expect(page.locator('.ra-status')).toContainText('未保存')
    await noPartial(page)
    await expect(button(page, '重新发送')).toBeInViewport()
    await expect(field(page)).toHaveValue(run.body.text)
    assert.deepEqual(state.stops, [{ sid: run.sid, body: { command: 'stop', runId: run.id, clientMessageId: run.body.clientMessageId } }])
    assert.deepEqual(state.reads, [{ sid: run.sid, id: run.body.clientMessageId }])
    assert.equal(await marker(page), null)
    await page.waitForFunction(() => window.readerReleased)
    assert.equal(state.runs.length, 1)
  })
}

test('the isolated lab allows detail and compare but exposes no calendar or unsupported writes', async t => {
  const { page, state } = await fixture(t, { laboratory:true, viewport:{width:320,height:568} })
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header), commit(state, run, header)], true)
  await expect(answers(page)).toHaveCount(1)
  await expect(button(page, '预约看房')).toHaveCount(0)
  await expect(button(page, '加入对比')).toHaveCount(3)
  await expect(button(page, '查看详情')).toHaveCount(3)
  await button(page, '展开侧边栏').tap()
  await expect(button(page, '主对话')).toBeVisible()
  await expect(button(page, '看房日历')).toHaveCount(0)
  await expect(button(page, '长期偏好')).toHaveCount(0)
  await button(page, '收起侧边栏').tap()
  await button(page, '补充找房条件').tap()
  await expect(button(page, '填入对话框')).toBeVisible()
  await expect(button(page, '长期偏好')).toHaveCount(0)
  assert.equal(state.runs.length, 1)
  assert.deepEqual(state.checks, [])
})

test('only edited unsent drafts survive a refresh and are removed before sending or clearing', async t => {
  const { page, state } = await fixture(t, { allowDrafts:true })
  const slots = () => page.evaluate(() => Object.keys(sessionStorage).filter(k => k.startsWith('ra:unsent:')))
  await field(page).fill('合成的未发送草稿')
  await page.reload()
  await expect(field(page)).toHaveValue('合成的未发送草稿')
  await field(page).fill('')
  assert.deepEqual(await slots(), [])
  await field(page).fill('合成消息')
  assert.equal((await slots()).length,1)
  await field(page).press('Enter')
  await page.waitForFunction(() => !!window.wire)
  assert.deepEqual(await slots(), [])
  const run = state.runs[0]
  await emit(page, [waiting(run), cards(run), textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  await button(page, '停止生成').click()
  await expect(field(page)).toHaveValue('合成消息')
  assert.deepEqual(await slots(), [])
  await field(page).fill('另一个会话草稿')
  await page.reload()
  await expect(field(page)).toHaveValue('另一个会话草稿')
  await field(page).fill('')
  await page.reload()
  await expect(field(page)).toHaveValue('')
  assert.equal(state.runs.length,1)
})

test('stopped verbatim retry keeps its original message ID across a session switch', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  await button(page, '停止生成').click()
  await expect(button(page, '重新发送')).toBeEnabled()
  for (const sid of ['other', 'main']) {
    await button(page, '展开侧边栏').click()
    await button(page, sid).click()
    await expect(field(page)).toHaveValue(sid === 'other' ? '' : run.body.text)
  }
  assert.equal(state.runs.length,1)
  const retry = await send(page, state, run.body.text)
  assert.deepEqual(retry.body, run.body)
  await emit(page, [waiting(retry), cards(retry), textFrame(retry, header), commit(state, retry, header)], true)
  await expect(answers(page)).toHaveCount(1)
  assert.equal(state.runs.length,2)
})

test('reloading a pending turn rejects a contradictory card ID until the same GET is corrected', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  commit(state,run)
  const answer = state.sessions.main.messages.at(-1)
  answer.unitIds.reverse()
  await page.reload()
  await expect(button(page, '刷新会话')).toBeVisible()
  await expect(field(page)).toBeDisabled()
  await expect(answers(page)).toHaveCount(0)
  assert.equal(await marker(page),run.body.clientMessageId)
  answer.unitIds.reverse()
  await button(page, '刷新会话').click()
  await expect(page.locator('.ra-card')).toHaveCount(3)
  await expect(prose(page)).toHaveText(header + tail)
  assert.equal(await marker(page),null)
  assert.equal(state.runs.length,1)
})

test('a refreshed older card still checks the original message and not the current list', async t => {
  const { page, state } = await fixture(t)
  const first = await startPreview(page,state)
  await emit(page,[textFrame(first,header), commit(state,first,header)],true)
  await expect(answers(page)).toHaveCount(1)
  const second = await startPreview(page,state)
  await emit(page,[textFrame(second,tail), commit(state,second,tail)],true)
  await expect(answers(page)).toHaveCount(2)
  await page.reload()
  await expect(answers(page)).toHaveCount(2)
  const old = answers(page).first()
  await expect(old.locator('.ra-prose')).toHaveText(header)
  await expect(old.locator('.ra-price').first()).toContainText('2,110')
  await button(old,'查看详情').first().click()
  await expect(page.getByRole('alert')).toContainText('下架')
  assert.deepEqual(state.checks,[{messageId:first.id,unitId:homes[0].unitId}])
  assert.equal(state.runs.length,2)
})

test('stopping before session creation returns immediately and never sends a run', async t => {
  const { page, state } = await fixture(t)
  state.hold = 'create'
  await field(page).fill('未发送草稿')
  await button(page, '发送').click()
  await page.waitForFunction(() => window.holding === 'create')
  await button(page, '停止生成').click()
  await expect(page.locator('.ra-status')).toContainText('尚未发出')
  await expect(field(page)).toHaveValue('未发送草稿')
  assert.equal(state.runs.length, 0)
  assert.equal(state.stops.length, 0)
  assert.equal(await marker(page), null)
  assert.deepEqual(await page.evaluate(() => window.aborted), ['create'])
})

test('stopping before SSE headers aborts fetch, reconciles the same ID and never sends a fabricated stop', async t => {
  const { page, state } = await fixture(t)
  state.hold = 'headers'
  state.pending = 1
  const run = await send(page, state)
  await page.waitForFunction(() => window.holding === 'headers')
  await button(page, '停止生成').click()
  await expect(button(page, '停止生成')).toBeDisabled()
  await expect(page.locator('.ra-status')).toContainText('未保存')
  assert.equal(state.reads.length, 2)
  assert.ok(state.reads.every(read => read.sid === run.sid && read.id === run.body.clientMessageId))
  assert.equal(state.stops.length, 0)
  assert.equal(state.runs.length, 1)
  assert.deepEqual(await page.evaluate(() => window.aborted), ['headers'])
})

test('a stop racing a successful commit recovers the exact answer and does not offer resubmission', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  commit(state, run)
  await button(page, '停止生成').click()
  await expect(answers(page)).toHaveCount(1)
  await expect(page.locator('.ra-status')).toContainText('已保存完整回复')
  await noPartial(page)
  assert.equal(await prose(page).textContent(), header + tail)
  await expect(button(page, '重新发送')).toHaveCount(0)
  await expect(field(page)).toHaveValue('')
  assert.equal(state.runs.length, 1)
  assert.equal(state.stops.length, 1)
})

test('rapid stop, Enter and intentional retry wait for release and reuse the exact original request', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  state.pending = 1
  await button(page, '停止生成').click()
  await expect(button(page, '停止生成')).toBeDisabled()
  await field(page).fill(run.body.text)
  await field(page).press('Enter')
  await expect(button(page, '重新发送')).toBeEnabled()
  assert.equal(state.runs.length, 1)
  assert.equal(state.reads.length, 2)
  const retry = await send(page, state, '', '重新发送')
  assert.deepEqual(retry.body, run.body)
  assert.notEqual(retry.id, run.id)
  await emit(page, [waiting(retry), cards(retry), textFrame(retry, header), textFrame(retry, tail), commit(state, retry)], true)
  await expect(answers(page)).toHaveCount(1)
  await noPartial(page)
  assert.equal(state.stops.length, 1)
  assert.equal(state.runs.length, 2)
  assert.equal(state.sessions.main.messages.length, 2)
  await page.reload()
  await expect(answers(page)).toHaveCount(1)
  assert.equal(await prose(page).textContent(), header + tail)
})

test('refresh after acknowledged stop preserves the previous transcript without stale previews or a new run', async t => {
  const { state, page } = await fixture(t)
  const first = await send(page, state)
  await emit(page, [waiting(first), textFrame(first, '先前的一条回复'), commit(state, first, '先前的一条回复', { withCards: false })], true)
  await expect(answers(page)).toHaveCount(1)
  const second = await startPreview(page, state)
  await emit(page, [textFrame(second, header)])
  await expect(prose(page)).toHaveCount(2)
  await button(page, '停止生成').click()
  await expect(button(page, '重新发送')).toBeEnabled()
  await page.reload()
  await expect(answers(page)).toHaveCount(1)
  await expect(prose(page)).toHaveText('先前的一条回复')
  await expect(field(page)).toHaveValue('')
  await noPartial(page)
  assert.equal(await marker(page), null)
  assert.equal(state.reads.at(-1).id, null)
  assert.equal(state.stops.length, 1)
  assert.equal(state.runs.length, 2)
  assert.equal(state.sessions.main.messages.length, 2)
})

test('lost stream before commit, failed lookup and explicit retry use one original message ID', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  state.failRead = true
  await emit(page, [textFrame(run, header)], true)
  await expect(button(page, '刷新会话')).toBeVisible()
  await noPartial(page)
  assert.equal(await marker(page), run.body.clientMessageId)
  await field(page).fill('编辑中的草稿')
  await field(page).press('Enter')
  await expect(button(page, '发送')).toBeDisabled()
  assert.equal(state.runs.length, 1)
  state.failRead = false
  await button(page, '刷新会话').click()
  await expect(button(page, '重试本轮')).toBeVisible()
  await expect(field(page)).toHaveValue('编辑中的草稿')
  const retry = await send(page, state, '', '重试本轮')
  assert.deepEqual(retry.body, run.body)
  await emit(page, [waiting(retry), cards(retry), textFrame(retry, header), textFrame(retry, tail), commit(state, retry)], true)
  await expect(answers(page)).toHaveCount(1)
  await expect(field(page)).toHaveValue('编辑中的草稿')
  assert.equal(await marker(page), null)
})

test('lost terminal frame after commit recovers exactly one pair without resubmission', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  const head = textFrame(run, header)
  commit(state, run)
  await emit(page, [head], true)
  await expect(answers(page)).toHaveCount(1)
  await noPartial(page)
  assert.equal(await prose(page).textContent(), header + tail)
  await expect(page.locator('.ra-error')).toHaveCount(0)
  assert.equal(state.reads.length, 1)
  assert.equal(state.runs.length, 1)
  assert.equal(await marker(page), null)
})

for (const fault of ['wrong run', 'rewrite on stop', 'changed card', 'orphan answer']) {
  test('interrupted live recovery retains its marker and rejects ' + fault + ' across manual reads', async t => {
    const { page, state } = await fixture(t)
    const run = await startPreview(page, state)
    await emit(page, [textFrame(run, header)])
    await expect(prose(page)).toHaveText(header)
    commit(state, run)
    const correct = state.sessions.main
    const bad = state.sessions.main = structuredClone(correct)
    const reply = bad.messages.at(-1)
    if (fault === 'wrong run') reply.id = bad.lastRun.runId = 'f'.repeat(32)
    if (fault === 'rewrite on stop') reply.text = '另一段正文'
    if (fault === 'changed card') {
      reply.units[0].monthlyRentFen = 999000
      bad.units[0].monthlyRentFen = 999000
    }
    if (fault === 'orphan answer') bad.messages.shift()
    if (fault === 'rewrite on stop') await button(page, '停止生成').click()
    else await emit(page, [], true)
    await expect(button(page, '刷新会话')).toBeVisible()
    await noPartial(page)
    await expect(button(page, '重试本轮')).toHaveCount(0)
    await expect(answers(page)).toHaveCount(0)
    await expect(page.locator('.ra-card')).toHaveCount(0)
    await field(page).fill('另一条输入')
    await field(page).press('Enter')
    await expect(button(page, '发送')).toBeDisabled()
    assert.equal(await marker(page), run.body.clientMessageId)
    const stored = await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]))
    for (const privateValue of [header, tail, run.body.text, preview[0].district, '另一条输入'])
      assert.ok(!stored.includes(privateValue))
    await button(page, '刷新会话').click()
    await expect.poll(() => state.reads.length).toBe(2)
    await expect(button(page, '刷新会话')).toBeVisible()
    await expect(answers(page)).toHaveCount(0)
    assert.equal(await marker(page), run.body.clientMessageId)
    state.sessions.main = correct
    await button(page, '刷新会话').click()
    await expect(answers(page)).toHaveCount(1)
    await expect(answers(page)).toHaveAttribute('data-msg', run.id)
    assert.equal(await prose(page).textContent(), header + tail)
    await expect(field(page)).toHaveValue('另一条输入')
    assert.equal(await marker(page), null)
    assert.equal(state.runs.length, 1)
    assert.equal(state.reads.length, 3)
    assert.ok(state.reads.every(read => read.sid === run.sid && read.id === run.body.clientMessageId))
  })
}

test('a failed stop acknowledgement and a lost retry terminal use the new attempt for the same client ID', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  state.failStop = true
  state.pending = 1
  await button(page, '停止生成').click()
  await expect(button(page, '重新发送')).toBeEnabled()
  assert.equal(state.reads.length, 2)
  assert.equal(state.runs.length, 1)
  const retry = await send(page, state, '', '重新发送')
  assert.deepEqual(retry.body, run.body)
  assert.notEqual(retry.id, run.id)
  const fresh = '重新核实了新的详情。'
  await emit(page, [waiting(retry), textFrame(retry, fresh)])
  await expect(prose(page)).toHaveText(fresh)
  commit(state, retry, fresh + tail, { withCards: false })
  await emit(page, [], true)
  await expect(answers(page)).toHaveCount(1)
  await expect(answers(page)).toHaveAttribute('data-msg', retry.id)
  assert.equal(await prose(page).textContent(), fresh + tail)
  assert.equal(await marker(page), null)
  assert.equal(state.runs.length, 2)
  assert.equal(state.stops.length, 1)
  assert.equal(state.reads.length, 3)
  assert.ok(state.reads.every(read => read.id === run.body.clientMessageId))
})

test('a duplicate full receipt can use a new SSE envelope without overwriting the saved run', async t => {
  const { page, state } = await fixture(t)
  const run = await send(page, state)
  commit(state, run)
  const saved = state.sessions.main
  const original = 'e'.repeat(32)
  saved.lastRun.runId = saved.messages.at(-1).id = original
  await emit(page, [{ type: 'completed', seq: 1, runId: run.id, data: { view: saved, action: 'sync' } }], true)
  await expect(answers(page)).toHaveCount(1)
  await expect(answers(page)).toHaveAttribute('data-msg', original)
  assert.equal(await prose(page).textContent(), header + tail)
  assert.equal(await marker(page), null)
  assert.equal(state.reads.length, 0)
  assert.equal(state.runs.length, 1)
})

test('later searches may replace the current list while interrupted recovery verifies original cards', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  commit(state, run)
  const original = state.sessions.main
  const newer = structuredClone(original)
  newer.version = 4
  newer.listVersion = 2
  newer.lastRun.runId = newer.messages[1].id = 'e'.repeat(32)
  newer.messages[0].id = 'later-question'
  newer.messages[0].text = '后续找房'
  newer.messages[1].listVersion = newer.listVersion
  newer.messages[1].text = '另一标签页的新一批。'
  newer.units[0].revision = 9
  newer.units[0].monthlyRentFen = 350000
  newer.messages = [...original.messages, ...newer.messages]
  state.sessions.main = newer
  await emit(page, [], true)
  await expect(answers(page)).toHaveCount(2)
  await expect(answers(page).first()).toHaveAttribute('data-msg', run.id)
  assert.equal(await prose(page).first().textContent(), header + tail)
  await expect(prose(page).last()).toHaveText('另一标签页的新一批。')
  assert.equal(state.runs.length, 1)
  assert.equal(state.reads.length, 1)
  assert.equal(await marker(page), null)
})

test('hard reload checks the saved pair against its own latest run without a stored prefix', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  commit(state, run)
  state.sessions.main.lastRun.runId = 'e'.repeat(32)
  await page.reload()
  await expect(button(page, '刷新会话')).toBeVisible()
  await expect(answers(page)).toHaveCount(0)
  await expect(field(page)).toBeDisabled()
  assert.equal(await marker(page), run.body.clientMessageId)
  state.sessions.main.lastRun.runId = run.id
  await button(page, '刷新会话').click()
  await expect(answers(page)).toHaveCount(1)
  await expect(answers(page)).toHaveAttribute('data-msg', run.id)
  assert.equal(state.runs.length, 1)
  assert.equal(await marker(page), null)
})

for (const fault of ['gap', 'conflict', 'wrong list', 'wrong message', 'foreign run', 'non-readonly']) {
  test('live Edge never paints the invalid segment on ' + fault, async t => {
    const { page, state } = await fixture(t)
    const run = await send(page, state)
    const start = waiting(run)
    const good = textFrame(run, header)
    const bad = textFrame(run, '不应显示的内容')
    const events = [start, good, bad]
    if (fault === 'gap') bad.seq++
    if (fault === 'conflict') bad.seq--
    if (fault === 'wrong list') bad.data.listVersion++
    if (fault === 'wrong message') bad.data.clientMessageId = 'different'
    if (fault === 'foreign run') bad.runId = 'f'.repeat(32)
    if (fault === 'non-readonly') {
      const altered = cards(run)
      altered.seq = 2
      altered.data.readOnly = false
      events.splice(1, 1, altered)
    }
    await emit(page, events)
    await expect(button(page, '重试本轮')).toBeVisible()
    await noPartial(page)
    await expect(answers(page)).toHaveCount(0)
    assert.equal(await page.evaluate(() => JSON.stringify(window.renders).includes('不应显示的内容')), false)
    assert.equal(state.reads.length, 1)
    assert.equal(state.runs.length, 1)
    await page.waitForFunction(() => window.readerReleased)
  })
}

test('reload waits for the original lease, then shows the committed answer only once', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  state.pending = 2
  await page.reload()
  await expect(page.locator('.ra-status')).toContainText('正在核对')
  await expect(field(page)).toBeDisabled()
  await expect(previewCards(page)).toHaveCount(0)
  commit(state, run)
  await expect(answers(page)).toHaveCount(1)
  await expect(field(page)).toBeEnabled()
  await noPartial(page)
  assert.equal(await prose(page).textContent(), header + tail)
  assert.ok(state.reads.length >= 3)
  assert.ok(state.reads.every(read => read.id === run.body.clientMessageId && read.sid === run.sid))
  assert.equal(state.runs.length, 1)
  assert.equal(await marker(page), null)
})

test('a failed reload lookup blocks new sends until the original session has been checked', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  state.failRead = true
  await page.reload()
  await expect(button(page, '刷新会话')).toBeVisible()
  await expect(field(page)).toBeDisabled()
  await expect(button(page, '发送')).toBeDisabled()
  await expect(button(page, '关闭提示')).toHaveCount(0)
  assert.equal(await marker(page), run.body.clientMessageId)
  state.failRead = false
  await button(page, '刷新会话').click()
  await expect(field(page)).toBeEnabled()
  await expect(field(page)).toHaveValue('')
  await expect(page.locator('.ra-status')).toContainText('未保存')
  assert.equal(await marker(page), null)
  assert.equal(state.created, 1)
  assert.equal(state.runs.length, 1)
})

test('malformed saved pair cannot clear the pending marker or enable blind retry', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  state.sessions.main = { ...run.base, version: 1, messages: [{ id: run.body.clientMessageId, role: 'user', text: run.body.text }] }
  await emit(page, [], true)
  await expect(button(page, '刷新会话')).toBeVisible()
  assert.equal(await marker(page), run.body.clientMessageId)
  await expect(answers(page)).toHaveCount(0)
  await expect(button(page, '重试本轮')).toHaveCount(0)
  commit(state, run)
  await button(page, '刷新会话').click()
  await expect(answers(page)).toHaveCount(1)
  assert.equal(await marker(page), null)
  assert.equal(state.runs.length, 1)
})

test('switching sessions aborts the old stream, restores the intended transcript and never auto-resends', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  await field(page).fill('仅原会话草稿')
  await button(page, '展开侧边栏').click()
  await button(page, 'other').click()
  await expect(prose(page)).toHaveText('另一会话的回答')
  await expect(field(page)).toHaveValue('')
  await noPartial(page)
  await page.waitForFunction(() => window.readerReleased)
  assert.equal(state.stops.length, 1)
  assert.equal(state.stops[0].body.runId, run.id)
  await button(page, '展开侧边栏').click()
  await button(page, 'main').click()
  await expect(page.locator('.ra-status')).toContainText('未保存')
  await expect(field(page)).toHaveValue('仅原会话草稿')
  await expect(answers(page)).toHaveCount(0)
  assert.equal(state.reads.at(-1).id, run.body.clientMessageId)
  assert.equal(state.runs.length, 1)
})

test('a new conversation cancels a preview and a second conversation cannot inherit its marker or text', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  await button(page, '新对话').click()
  await noPartial(page)
  await expect(page.locator('.ra-home')).toBeVisible()
  const next = await send(page, state, '第二个会话的问题')
  assert.notEqual(next.sid, run.sid)
  await emit(page, [waiting(next), textFrame(next, '独立回复'), commit(state, next, '独立回复', { withCards: false })], true)
  await expect(prose(page)).toHaveText('独立回复')
  assert.equal(state.stops[0].body.runId, run.id)
  await page.reload()
  await expect(prose(page)).toHaveText('独立回复')
  assert.equal(state.reads.at(-1).sid, next.sid)
  assert.equal(state.reads.at(-1).id, null)
})

test('keyed account switch detaches old reader without ever sending old data as the next tenant', async t => {
  const { state, page } = await fixture(t)
  const run = await startPreview(page, state)
  await emit(page, [textFrame(run, header)])
  await expect(prose(page)).toHaveText(header)
  await field(page).fill('前一租客的草稿')
  await page.evaluate(() => window.changeTenant('tenant-b'))
  await page.waitForFunction(() => window.readerReleased)
  await expect(field(page)).toHaveValue('')
  await noPartial(page)
  await expect(page.locator('.ra-card,.ra-prose,.ra-bubble')).toHaveCount(0)
  const other = await send(page, state, '另一租客问题')
  assert.equal(other.sid, 'tenant-b')
  await emit(page, [waiting(other), textFrame(other, '另一租客回复'), commit(state, other, '另一租客回复', { withCards: false })], true)
  await expect(prose(page)).toHaveText('另一租客回复')
  await page.evaluate(() => window.changeTenant('tenant-a'))
  await expect(page.locator('.ra-status')).toContainText('未保存')
  await expect(page.locator('.ra-card,.ra-prose,.ra-bubble')).toHaveCount(0)
  assert.equal(state.reads.at(-1).id, run.body.clientMessageId)
  assert.equal(state.runs.length, 2)
  assert.equal(state.stops.length, 0)
})

test('concurrent same-session tabs resolve the losing preview and sync later commits without overwriting drafts', async t => {
  const { state, page, tab } = await fixture(t)
  const first = await startPreview(page, state)
  const other = await tab(first.sid)
  const second = await send(other, state, '另一标签页的问题')
  assert.deepEqual([second.body.version, second.body.listVersion], [0, 0])
  await emit(other, [waiting(second), cards(second), textFrame(second, '输掉竞争的预览')])
  await expect(prose(other)).toHaveText('输掉竞争的预览')
  await emit(page, [textFrame(first, header), textFrame(first, tail), commit(state, first)], true)
  await expect(answers(page)).toHaveCount(1)
  await emit(other, [packet(second, 'failed', { message: '版本冲突', httpStatus: 409 })], true)
  await noPartial(other)
  await expect(answers(other)).toHaveCount(1)
  assert.equal(await prose(other).textContent(), header + tail)
  await expect(button(other, '重试本轮')).toHaveCount(0)
  await expect(field(other)).toHaveValue(second.body.text)
  const third = await send(page, state, '继续询问')
  assert.deepEqual([third.body.version, third.body.listVersion], [1, 1])
  await emit(page, [waiting(third), textFrame(third, '自动同步的回复'), commit(state, third, '自动同步的回复', { withCards: false })], true)
  await expect(answers(other)).toHaveCount(2)
  await expect(prose(other).last()).toHaveText('自动同步的回复')
  await expect(field(other)).toHaveValue(second.body.text)
  await expect(other.getByRole('alert')).toContainText('另一页面')
  assert.equal(state.runs.length, 3)
  assert.equal(state.sessions.main.messages.length, 4)
})

for (const protocol of ['delta', 'v1']) {
  test('health negotiation preserves ' + protocol + ' clients, original post-commit text and cards', async t => {
    const { page, state } = await fixture(t, { protocol })
    const run = await send(page, state)
    assert.equal(run.body.streamFormat, protocol === 'delta' ? 'delta' : undefined)
    await expect(button(page, '停止生成')).toHaveCount(0)
    await emit(page, [waiting(run), packet(run, 'answer_delta', { text: header })])
    await expect(prose(page)).toHaveText(header)
    await emit(page, [packet(run, 'answer_delta', { text: tail }), commit(state, run, header + tail, { legacy: true })], true)
    await noPartial(page)
    await expect(answers(page)).toHaveCount(1)
    await expect(page.locator('.ra-card')).toHaveCount(3)
    await expect(page.locator('.ra-after')).toHaveText('旧版追问')
    assert.equal(await prose(page).textContent(), header + tail)
    assert.equal(state.reads.length, 0)
    assert.equal(await marker(page), null)
  })
}

test('degraded live text and verified cards commit once without a second follow-up', async t => {
  const { page, state } = await fixture(t)
  const run = await startPreview(page, state)
  const text = '文字回复暂时不可用，已核实的房源见卡片。'
  await emit(page, [
    packet(run, 'answer_delta', { ...binding(run), text, degraded: true }),
    commit(state, run, text, { degraded: true }),
  ], true)
  await noPartial(page)
  await expect(answers(page)).toHaveCount(1)
  await expect(prose(page)).toHaveText(text)
  await expect(page.locator('.ra-card')).toHaveCount(3)
  await expect(page.locator('.ra-after')).toHaveCount(0)
  assert.equal(state.reads.length, 0)
})
