// node --test test/edge-probe.mjs
// Validate the measurement code on a disposable loopback HTTP origin. Samples
// use only synthetic data and clocks. They are never real streaming evidence.
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { setTimeout as delay } from 'node:timers/promises'
import { build } from 'vite'
import vue from '@vitejs/plugin-vue'
import { chromium } from '@playwright/test'
import measurement from '../../../M74/browser.cjs'
import demo from '../../../windows/demo_browser.cjs'

const files = new Map()
let browser
before(async () => {
  const result = await build({
    configFile: false, envFile: false, plugins: [vue()], mode: 'transit-lab', logLevel: 'error',
    build: { write: false },
  })
  for (const file of result.output) {
    const contentType = file.fileName.endsWith('.css') ? 'text/css' : file.fileName.endsWith('.js') ? 'text/javascript' : 'text/html'
    files.set('/' + file.fileName, { contentType, body: file.type === 'chunk' ? file.code : file.source })
  }
  assert.ok(files.has('/index.html'))
  browser = await chromium.launch({ channel: process.platform === 'win32' ? 'msedge' : 'chromium', headless: true })
  console.log('Synthetic HTTP probe tests only. Edge version', browser.version())
})
after(async () => { await browser?.close() })

const preview = [1, 2, 3].map(i => ({
  unitId: String(i), revision: i, monthlyRentFen: 201000 + i * 100, area: i + 20,
  rentalMode: 'WHOLE', district: '滨江区', facing: '南',
}))
const units = preview.map((u, i) => ({
  ...u, propertyId: u.unitId, name: '模拟' + i, city: '杭州市', layout: '开间', petPolicy: 'UNKNOWN',
  sourceRef: '合成', publicDescription: '', bath: null,
}))
const head = '这是合成数据上的独立测量。'
const tail = '\n这段补充内容仅用来检验客户端能否观察到第二次显示，所有房源、时间和上游事件均为模拟，不能代替真实供应商时序，也不应用于计算线上性能。'
const base = '/api/agent/v1/'

function mockServer(kind, state) {
  const lab = kind === 'demo-lab', controlled = state.protocol === 'delta', standard = kind === 'standard'
  const session = {
    profile: 'enjoyrent', sessionId: 'mock', version: 0, listVersion: 0, filters: {}, units: [], messages: [],
  }
  return createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1')
    const file = files.get(url.pathname === '/' ? '/index.html' : url.pathname)
    if (file) {
      res.writeHead(200, { 'content-type': file.contentType + '; charset=utf-8' })
      res.end(file.body)
      return
    }
    const json = body => {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify(body))
    }
    if (url.pathname === base + 'health') return json({ mode: 'enjoyrent', orchestration: {
      enabled: true, ...(!controlled && { streamFormat: 'live' }) } })
    if (url.pathname === base + 'capabilities') return json({ commute: lab })
    if (url.pathname === base + 'sessions') {
      if (standard && req.method === 'POST') {
        state.created=(state.created||0)+1
        Object.assign(session,{sessionId:'mock'+state.created,version:0,listVersion:0,units:[],messages:[]})
        delete session.lastRun
      }
      return json(session)
    }
    if (url.pathname === base + 'sessions/'+session.sessionId) {
      const q = url.searchParams.get('pending')
      if (q) state.reads++
      return json({ ...session, ...(q ? { pendingRun: state.pending === q } : {}) })
    }
    if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return }
    if (url.pathname !== base + 'sessions/'+session.sessionId+'/runs' || req.method !== 'POST') {
      state.errors.push('unexpected API request')
      res.writeHead(403); res.end()
      return
    }
    let raw = ''
    for await (const chunk of req) raw += chunk
    const body = JSON.parse(raw)
    if (body.command === 'stop') {
      if (Object.keys(body).length !== 3) state.errors.push('unexpected stop payload')
      const stopped = state.pending === body.clientMessageId
      if (stopped) state.pending = null
      state.stops++
      return json({ stopped })
    }
    state.posts++
    state.pending = body.clientMessageId
    const runId = state.posts.toString(16).padStart(32, '0')
    const hold = kind === 'cancel' && state.posts === 1 || kind === 'recover' && state.posts === 2
    const compare = (kind === 'long' || kind === 'demo-main') && state.posts === 2 || standard && session.version >= 2
    const explain = standard && session.version === 1
    const detail = lab && state.posts > 1
    const search = !compare && !detail && !explain
    let seq = 0
    const packets = []
    if (kind === 'long' || lab) (state.exchanges ??= []).push({ body, packets, path: url.pathname })
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' })
    const push = (type, data) => {
      seq++
      const event = { seq, runId, type, data }
      if (kind === 'long' || lab) packets.push(structuredClone({ ...event, wireId: String(seq), wireType: type }))
      res.write('event: ' + type + '\nid: ' + seq + '\ndata: ' + JSON.stringify(event) + '\n\n')
    }
    const binding = { clientMessageId: body.clientMessageId, version: session.version, listVersion: session.listVersion }
    push('progress', { message: '核对中' })
    if (search && !controlled) push('preview', { ...binding, readOnly: true, units: preview, listVersion: session.listVersion + 1 })
    if (hold) {
      res.on('close', () => { if (state.pending === body.clientMessageId) state.pending = null })
      return
    }
    await delay(120)
    const start = Date.now()
    if (!controlled) push('answer_delta', { ...binding, text: head })
    await delay(260)
    const end = Date.now()
    if (!controlled) push('answer_delta', { ...binding, text: tail })
    const baseMessages = session.messages.length
    const baseVersion = session.version
    session.version++
    if (search) session.listVersion++
    session.units = units
    const tool = explain?'inspect_home':compare?'compare_homes':detail?'estimate_commute':'search_homes'
    session.lastRun = { runId, agents: [{ kind: 'tool', name: tool, status: 'ok' }], plan: [], degraded: [] }
    const msg = {
      role: 'assistant', id: runId, ...(controlled ? {after:'合成的旧版补充'} : {responseMode:'model'}), text: head + tail,
      ...(compare ? { comparison: units.slice(0, 2), comparisonIds: units.slice(0, 2).map(u => u.unitId),
        differences: { deltaFen: 100, deltaAreaM2: 1, larger: 'h2', cheaper: 'h1' } }
        : detail ? { routeCard: units[1], routeUnitId: units[1].unitId }
          : explain ? {} : { units, unitIds: units.map(u => u.unitId), listVersion: session.listVersion }),
    }
    if (lab) msg.commute = { name:'杭州东站', district:'', day:new Date(Date.now()+32*3600000).toISOString().slice(0,10),
      departure:'08:00', metro:false, strategy:state.posts===3?'changes':'fast', limit:5400 }
    session.messages.push({ role: 'user', id: body.clientMessageId, text: body.text }, msg)
    if (kind === 'long') state.snapshot = structuredClone(session)
    state.pending = null
    if (!detail && !explain) push(compare ? 'comparison' : 'candidates', { units: compare ? msg.comparison : units, listVersion: session.listVersion })
    if (lab) {
      const items = (detail ? [units[1]] : units).map(({unitId, revision, name}, i) => ({
        unitId, revision, name, status:'OK', seconds:1523+i,
        ...(detail && {transfers:0, meters:50, legs:[{mode:'walk',meters:50},
          {mode:'bus',line:'示例公交',board:'模拟起站',alight:'模拟终站'}]}),
      }))
      push('commute', {kind:detail?'directions':'summary',messageId:runId,version:session.version,
        listVersion:session.listVersion,checkedAt:new Date().toISOString(),conditions:msg.commute,items,
        verified:items.length,examined:items.length,latest:detail,source:'合成示例'})
    }
    if (controlled) push('answer_delta', { text: head + tail })
    push('completed', {
      action: compare ? 'compare' : detail ? 'directions' : explain ? 'explain' : 'search', status: 'completed', baseMessages, baseVersion,
      view: { ...session, messages: session.messages.slice(-2) },
      timings: standard || controlled || lab ? {} : { upstreamStartAt:start,upstreamFirstAt: start, headReadyAt:start,
        upstreamDeltas:2,trustedSegments:2,trustedAt: start, textSentAt: start, upstreamEndAt: end, committedAt: end },
    })
    res.end()
  })
}

for (const kind of ['long', 'cancel', 'recover', 'drop', 'mobile']) {
  test('synthetic HTTP validates Edge measurement mode ' + kind, { timeout: 25000 }, async t => {
    const state = { reads: 0, posts: 0, stops: 0, errors: [] }
    const server = mockServer(kind, state)
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')
    const origin = 'http://127.0.0.1:' + server.address().port
    const ctx = await browser.newContext({ serviceWorkers: 'block', ...(kind === 'mobile'
      ? { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }
      : { viewport: { width: 1392, height: 912 } }) })
    t.after(async () => {
      await ctx.close()
      server.closeAllConnections()
      server.close()
    })
    await ctx.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue()
      state.errors.push('non-mock request')
      return route.abort()
    })
    const page = await ctx.newPage()
    page.setDefaultTimeout(6500)
    page.on('pageerror', error => state.errors.push(error.name))
    await page.addInitScript(measurement.installProbe)
    await page.goto(origin + '/')
    await page.locator('textarea[aria-label="找房条件"]').waitFor()
    const entries = measurement.report.entries
    const offset = entries.length
    if (kind === 'long') {
      await measurement.longReply(page)
      const rec = entries.at(-1)
      assert.ok(rec.proof && rec.reload && rec.wireBound && rec.domBound && rec.comparisonBound && rec.reloadBound)
      const inspect = ({ body, path, packets }) => measurement.inspectTurn(body, path, packets)
      const [seed, pair] = state.exchanges.map(inspect)
      // A refresh can race both sides of a commit. Neither a different owner
      // nor a different run with identical prose may count as recovery.
      const probe = {request:{ ...pair.request, text:seed.request.text }, path:state.exchanges[1].path, run:pair.run}
      assert.equal(measurement.checkRecovered(seed.view, probe, seed, false), undefined)
      const restored = structuredClone(state.snapshot)
      restored.messages[2].text = seed.request.text
      restored.messages[3] = { ...structuredClone(seed.msg), id:pair.run, listVersion:++restored.listVersion }
      assert.equal(measurement.checkRecovered(restored, probe, seed, true).run, pair.run)
      for (const invalidate of [
        x => x.sessionId = 'other', x => x.profile = 'other', x => x.version++, x => x.listVersion++,
        x => x.lastRun.runId = 'other', x => x.messages[1].text = '旧回复已变',
        x => x.messages[2].id = 'other', x => x.messages[3].id = 'other',
        x => x.messages[3].units[0].revision++, x => x.messages[3].unitIds.reverse(),
        x => x.messages[3].responseMode = 'degraded', x => x.messages.pop(),
      ]) {
        const broken = structuredClone(restored)
        invalidate(broken)
        assert.throws(() => measurement.checkRecovered(broken, probe, seed, true))
      }
      for (const invalidate of [
        x => x.packets[0].wireId = '999', x => x.packets[0].wireType = 'completed',
        x => x.packets[1].seq++, x => x.packets[1].runId = 'other',
        x => x.packets[1].data.clientMessageId = 'other', x => x.path += '/other',
        x => x.packets.at(-1).data.view.messages[0].id = 'other',
        x => x.packets.at(-1).data.view.listVersion++,
        x => x.packets.at(-1).data.view.messages[1].comparison[0].revision++,
      ]) {
        const broken = structuredClone(state.exchanges[1])
        invalidate(broken)
        assert.throws(() => inspect(broken))
      }
      for (const invalidate of [
        x => x.view.sessionId = 'other', x => x.request.listVersion++,
        x => x.msg.comparison.reverse(), x => x.msg.comparison[1].revision++,
        x => x.msg.differences.deltaFen++, x => x.msg.differences.deltaAreaM2++,
      ]) {
        const broken = structuredClone(pair)
        invalidate(broken)
        assert.throws(() => measurement.compareTurns(seed, broken))
      }
      for (const invalidate of [
        x => x.version++, x => x.messages[1].units[0].revision++,
        x => x.messages.at(-1).comparison.reverse(), x => x.messages[0].id = 'other',
        x => x.messages.at(-1).differences.deltaFen++,
      ]) {
        const saved = structuredClone(state.snapshot)
        invalidate(saved)
        assert.throws(() => measurement.verifyHistory(saved, [seed, pair]))
      }
      for (const patch of [
        { live: false }, { recovered: true }, { response: 'degraded' }, { identical: false },
        { chunks: [rec.fullSize] }, { previewActive: true }, { stages: { ...rec.stages, repair: 1 } },
        { stages: {} }, { status:'partial' }, { wireBound:false }, { domBound:false },
        { chunks:[1,1] }, {stages:{...rec.stages,trustedSegments:1}}, {stages:{...rec.stages,upstreamDeltas:1}},
        { stages:{...rec.stages,headReadyAt:rec.stages.trustedAt+1} },
        { stages:{...rec.stages,supplementRepair:1} },
        { stages: { ...rec.stages, upstreamEndAt: rec.paints[0].nextFrameAt } },
        { paints: [{ ...rec.paints[0], matched: false }, ...rec.paints.slice(1)] },
        { paints: [{ ...rec.paints[0], stillVisible: false }, ...rec.paints.slice(1)] },
        { paints: [rec.paints[0]] },
      ]) assert.equal(measurement.provesStreaming({ ...rec, ...patch }), false)
    } else if (kind === 'mobile') {
      await measurement.mobile(page)
      assert.equal(entries.at(-1).viewports.length, 3)
      assert.ok(entries.at(-1).reloadBound && entries.at(-1).viewports.every(item =>
        item.fieldVisible && item.sendVisible && item.cardsFit && !item.overflow))
    } else {
      await measurement.interruption(page, kind)
      const rec = entries.slice(offset).find(e => e.name === kind)
      assert.ok(rec.readback.settled && rec.readback.identityBound && rec.readback.historyBound)
      assert.equal(rec.runPosts, 1)
      assert.ok(state.reads > 0)
      if (kind === 'cancel') {
        assert.equal(state.stops, 1)
        assert.ok(rec.stop.noCommitVerified && rec.retryBound)
        assert.equal(rec.retryPosts,1)
        assert.equal(rec.stop.directRevocation, rec.stop.revoked)
      }
      if (kind === 'recover') assert.ok(rec.inFlight)
      if (kind === 'drop') assert.ok(rec.identical && rec.commitBound && rec.reloadBound)
    }
    const saved = JSON.stringify(entries.slice(offset))
    assert.ok(!saved.includes(head) && !saved.includes(tail) && !saved.includes('滨江区') && !saved.includes('模拟起站'))
    assert.equal(state.posts, ['drop', 'mobile'].includes(kind) ? 1 : 2)
    assert.deepEqual(state.errors, [])
  })
}

for (const [protocol,standard] of [['live',false],['delta',false],['live',true],['delta',true]]) {
  test('offline '+(standard?'standard batch':'compatibility exercise')+' through both synthetic sites ' + protocol, { timeout: 50000 }, async t => {
    const start = async kind => {
      const state = {protocol,posts:0,errors:[]}
      const server = mockServer(kind,state)
      server.listen(0,'127.0.0.1')
      await once(server,'listening')
      t.after(()=>{server.closeAllConnections();server.close()})
      return {state,origin:'http://127.0.0.1:'+server.address().port}
    }
    const main = await start(standard?'standard':'demo-main'), lab = await start('demo-lab')
    const ctx=await browser.newContext({serviceWorkers:'block',viewport:{width:1392,height:912}})
    t.after(()=>ctx.close())
    await ctx.route('**/*',route=>{
      if([main.origin,lab.origin].includes(new URL(route.request().url()).origin)) return route.continue()
      main.state.errors.push('unexpected host')
      return route.abort()
    })
    const page=await ctx.newPage()
    page.setDefaultTimeout(6000)
    if (standard) await page.addInitScript(measurement.installProbe)
    await page.goto(main.origin+'/')
    await page.locator('textarea[aria-label="找房条件"]').waitFor()
    if (standard) {
      const offset=measurement.report.entries.length
      measurement.report.labVerified=false
      await measurement.standard(page,lab.origin)
      const rows=measurement.report.entries.slice(offset)
      assert.equal(main.state.created,3)
      assert.equal(main.state.posts,10)
      assert.equal(lab.state.posts,2)
      assert.deepEqual([...main.state.errors,...lab.state.errors],[])
      assert.equal(rows.length,12)
      assert.ok(rows.every(r=>r.domBound && r.wireBound && !r.proof && r.live===(protocol==='live')))
      assert.equal(rows.filter(r=>r.reloadBound && r.comparisonBound).length,3)
      assert.equal(rows.filter(r=>r.inspectionBound).length,3)
      assert.equal(rows.filter(r=>r.journeyBound).length,2)
      assert.ok(measurement.report.labVerified)
      assert.doesNotMatch(JSON.stringify(rows),/合成数据|模拟起站|滨江区|杭州东站|示例公交/)
      return
    }
    await demo.exercise(page,lab.origin)
    assert.equal(main.state.posts,2)
    assert.equal(lab.state.posts,3)
    assert.deepEqual([...main.state.errors,...lab.state.errors],[])
    const [seed,details,replanned]=lab.state.exchanges.map(({body,path,packets})=>({
      ...measurement.inspectTurn(body,path,packets),trip:packets.find(p=>p.type==='commute').data,
    }))
    const expected={name:'杭州东站',strategy:'changes',day:seed.msg.commute.day}
    for(const invalidate of [
      t=>t.request.cardRefs[0].messageId='wrong',t=>t.request.cardRefs[0].unitId='1',
      t=>t.trip.items[0].revision++,t=>t.trip.items[0].status='UNAVAILABLE',t=>t.trip.items[0].transfers++,
      t=>t.trip.conditions.strategy='fast',t=>t.trip.listVersion++,t=>t.msg.routeCard.revision++,
      t=>t.trip.items[0].legs[1].board='',t=>t.trip.messageId='other',
    ]) {
      const broken=structuredClone(replanned)
      invalidate(broken)
      assert.throws(()=>demo.validateTrip(broken,expected,details,seed.msg.units[1]))
    }
  })
}
