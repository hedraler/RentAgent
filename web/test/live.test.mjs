import test from 'node:test'
import assert from 'node:assert/strict'
import { ask, client, matchesRecovery, stopTurn, turnOutcome } from '../src/api.ts'

const runId = 'a'.repeat(32)
const turn = { id: '12778c80-0579-479e-b7d1-a40732eff255', text: '测试', refs: [] }
const current = {
  sessionId: 'test', version: 6, listVersion: 2, profile: 'enjoyrent',
  messages: [{ role: 'user', id: 'q' }, { role: 'assistant', id: 'a' }],
}
const unit = {
  unitId: '11', revision: 1, monthlyRentFen: 225000, area: 39.1,
  rentalMode: 'WHOLE', district: '合成区', facing: '南',
}
const base = { clientMessageId: turn.id, version: 6, listVersion: 2 }
const preview = { ...base, listVersion: 3, readOnly: true, units: [unit] }
const head = { ...base, text: '已核实第一套。' }
const tail = { ...base, text: '\n朝南。' }
const answer = {
  id: runId, role: 'assistant', text: head.text + tail.text, responseMode: 'model',
  units: [unit], unitIds: ['11'], listVersion: 3,
}
const question = { role: 'user', id: turn.id, text: turn.text }
const view = {
  ...current, version: 7, listVersion: 3, messages: [question, answer],
  lastRun: { runId }, units: [unit],
}
const completed = { view, action: 'search', baseVersion: 6, baseMessages: 2 }
const packet = (seq, type, data, run = runId) =>
  'event: ' + type + '\r\nid: ' + seq + '\r\ndata: ' +
  JSON.stringify({ runId: run, seq, type, data }) + '\r\n\r\n'
const initial = packet(1, 'progress', { message: '核对中' })
const cards = packet(2, 'preview', preview)
const first = packet(3, 'answer_delta', head)
const body = initial + cards + first + packet(4, 'answer_delta', tail)
const end = packet(5, 'completed', completed)
const headers = { 'Content-Type': 'text/event-stream; charset=utf-8' }
test('gateway stop is a distinct command on the existing route, with no generated text or card payload', async () => {
  let calls = 0
  const request = client(async (url, options) => {
    calls++
    assert.equal(url, '/api/agent/v1/sessions/test/runs')
    assert.equal(options.method, 'POST')
    assert.equal(options.headers['X-Rent-Source'], 'enjoyrent')
    assert.equal(options.signal.aborted, false)
    assert.deepEqual(JSON.parse(options.body), { command: 'stop', runId, clientMessageId: turn.id })
    return Response.json({ stopped: true })
  })
  assert.deepEqual(await stopTurn('test', turn.id, runId, request), { stopped: true })
  await assert.rejects(stopTurn('test', turn.id, 'wrong', request), { status: 409 })
  await assert.rejects(stopTurn('test', '', runId, request), { status: 409 })
  assert.equal(calls, 1)
})

const run = (source, receive = () => {}, signal) => ask(
  current, turn, receive,
  async (url, options) => {
    assert.equal(url, '/api/agent/v1/sessions/test/runs')
    assert.deepEqual(JSON.parse(options.body), { ...base, text: turn.text, cardRefs: [], streamFormat: 'live' })
    return new Response(source, { headers })
  }, 'live', signal,
)

test('live receives UTF-8 byte by byte and deduplicates the preview and trusted segments', async () => {
  const events = []
  const raw = ': ping\r\n\r\n' + initial + cards + cards + first + first + packet(4, 'answer_delta', tail) + end
  const result = await run(new ReadableStream({
    start(controller) {
      for (const byte of new TextEncoder().encode(raw)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  }), (name, data) => events.push([name, data]))
  assert.deepEqual(events.map(([name]) => name), ['progress', 'preview', 'answer_delta', 'answer_delta'])
  assert.ok(events.every(([, data]) => data.runId === runId))
  assert.deepEqual(events[1][1].units, [unit])
  assert.equal(events.slice(2).map(([, data]) => data.text).join(''), answer.text)
  assert.deepEqual(result.view.messages, [...current.messages, question, answer])
  assert.equal(current.messages.length, 2)
})

test('malformed live envelopes and progress frames never become visible status text', async () => {
  for (const bad of [
    packet(1, 'progress', { message: '非法来源' }, 'not-a-run'),
    packet(1, 'progress', { message: ' ' }), packet(1, 'progress', { message: {} }),
    packet(1, 'progress', { message: '说明', reasoning_content: 'forbidden' }),
    packet(1, 'progress', { message: 'x'.repeat(181) }),
    initial.replace('"type":"progress"', '"type":"progress","extra":true'),
  ]) {
    let delivered = false
    await assert.rejects(run(bad, () => { delivered = true }))
    assert.equal(delivered, false)
  }
})

test('live rejects an invalid preview before delivering it to the renderer', async () => {
  for (const patch of [
    { readOnly: false }, { readOnly: 1 }, { version: 7 }, { listVersion: 2 }, { clientMessageId: 'other' },
    { units: [] }, { units: [unit, unit] }, { units: [{ ...unit, revision: -1 }] },
    { units: [{ ...unit, monthlyRentFen: 0 }] }, { units: [{ ...unit, area: 0 }] },
    { units: [{ ...unit, district: '<script>' }] }, { units: [{ ...unit, facing: 'https://invalid.invalid' }] },
    { units: [{ ...unit, photoFileId: 3 }] }, { units: [{ ...unit, route: {} }] },
    { units: [{ ...unit, unitId: ' ' }] }, { units: [{ ...unit, rentalMode: 'UNKNOWN' }] },
    { units: [unit, { ...unit, unitId: '2' }, { ...unit, unitId: '3' }, { ...unit, unitId: '4' }] },
    { confirmationToken: 'forbidden' },
  ]) {
    let painted = false
    await assert.rejects(run(initial + packet(2, 'preview', { ...preview, ...patch }), name => {
      if (name === 'preview') painted = true
    }))
    assert.equal(painted, false, JSON.stringify(patch))
  }
})

test('live validates the entire turn binding before a text segment can be painted', async () => {
  for (const patch of [
    { clientMessageId: 'other' }, { listVersion: 3 }, { listVersion: undefined }, { version: 7 },
    { text: '' }, { text: ' ' }, { text: null }, { text: 'x'.repeat(2600) }, { text: 'x\u0000' },
    { text: '\ud800' }, { reasoning_content: 'forbidden' }, { degraded: 'true' },
  ]) {
    let painted = false
    await assert.rejects(run(initial + packet(2, 'answer_delta', { ...head, ...patch }), name => {
      if (name === 'answer_delta') painted = true
    }))
    assert.equal(painted, false, JSON.stringify(patch).slice(0, 80))
  }
})

test('live never publishes conflicting duplicates, gaps, mixed runs or reordered fragments', async () => {
  for (const packet2 of [
    packet(3, 'answer_delta', tail), packet(5, 'answer_delta', tail),
    packet(4, 'answer_delta', tail, 'b'.repeat(32)),
    packet(4, 'answer_delta', tail).replace('id: 4', 'id: 3'),
    packet(4, 'answer_delta', tail).replace('event: answer_delta', 'event: progress'),
    packet(4, 'preview', preview), packet(4, 'answer_delta', { ...tail, degraded: true }),
    'data: ' + JSON.stringify({ type: 'answer_delta', data: tail }) + '\n\n',
  ]) {
    const events = []
    await assert.rejects(run(initial + cards + first + packet2 + end, name => events.push(name)))
    assert.deepEqual(events, ['progress', 'preview', 'answer_delta'])
  }
})

test('live requires a single matching commit including card order, revisions and exact trusted prose', async () => {
  for (const patch of [
    { text: head.text }, { text: tail.text + head.text }, { responseMode: 'unverified' },
    { responseMode: 'degraded' }, { responseMode: undefined }, { after: 'unexpected' },
    { id: 'other' }, { units: [] }, { units: [{ ...unit, monthlyRentFen: 1 }] },
    { units: [{ ...unit, unitId: 'other' }] }, { units: [{ ...unit, revision: 2 }] },
    { units: [{ ...unit, area: 25 }] }, { units: [{ ...unit, facing: '东' }] },
    { listVersion: 5 }, { unitIds: ['12'] },
  ]) {
    const next = { ...completed, view: { ...view, messages: [question, { ...answer, ...patch }] } }
    await assert.rejects(run(body + packet(5, 'completed', next)), undefined, JSON.stringify(patch))
  }
  for (const patch of [
    { version: 9 }, { sessionId: 'foreign' }, { profile: '甲' }, { listVersion: 2 },
    { lastRun: { runId: 'foreign' } }, { messages: [question] },
    { units: [{ ...unit, revision: 2 }] },
  ]) {
    await assert.rejects(run(body + packet(5, 'completed', { ...completed, view: { ...view, ...patch } })))
  }
})

test('degraded answers remain one atomic message and do not masquerade as model output', async () => {
  const fallback = { ...head, text: '文字回复暂时不可用。', degraded: true }
  const last = { ...answer, responseMode: 'degraded', text: fallback.text }
  const raw = initial + cards + packet(3, 'answer_delta', fallback)
  const done = packet(4, 'completed', { ...completed, view: { ...view, messages: [question, last] } })
  assert.equal((await run(raw + done)).view.messages.at(-1).responseMode, 'degraded')
  await assert.rejects(run(raw + packet(4, 'answer_delta', fallback)))
  await assert.rejects(run(raw + packet(4, 'completed', completed)))
})

test('live replay must consist of a full confirmed pair without stale transient evidence', async () => {
  const replay = { ...view, messages: [...current.messages, ...view.messages] }
  const complete = (v, seq = 1) => packet(seq, 'completed', { action: 'sync', view: v }, 'b'.repeat(32))
  const result = await run(complete(replay))
  assert.deepEqual(result.view, replay)
  assert.equal(result.frame, undefined)
  for (const patch of [
    { messages: [question] }, { messages: [answer, question] },
    { messages: [question, question] }, { messages: [question, answer, question, answer] },
    { messages: [...current.messages, question, { ...answer, text: '' }] },
    { version: 6 }, { profile: '乙' }, { listVersion: 1 }, { lastRun: { runId: 'f'.repeat(32) } },
  ]) await assert.rejects(run(complete({ ...replay, ...patch })))
  await assert.rejects(run(packet(1, 'progress', { message: '核对中' }, 'b'.repeat(32)) + complete(replay, 2)))
  assert.equal(turnOutcome(current, { ...replay, pendingRun: true }, turn.id, false), 'sync')
  assert.equal(turnOutcome(current, { ...current, pendingRun: true }, turn.id, false), 'sync')
})

test('live readback binds the original receipt to trusted content even if newer turns changed the list', () => {
  const next = { ...view, messages: [...current.messages, question, answer], pendingRun: false }
  const observed = { runId, prefix: head.text, preview: [unit] }
  const matches = candidate => matchesRecovery(candidate, turn.id, current, observed)
  assert.equal(matches(next), true)
  assert.equal(matches({ ...current, pendingRun: false }), true)
  assert.equal(matches({ ...next, pendingRun: true }), false)
  assert.equal(matches({ ...current, version: 5 }), false)
  assert.equal(matches({ ...next, messages: [...current.messages, answer] }), false)
  assert.equal(matches({ ...next, messages: [...current.messages, question] }), false)
  assert.equal(matches({ ...next, messages: [...current.messages, question, answer, question] }), false)
  assert.equal(matches({ ...next, units: [{ ...unit, revision: 2 }] }), false)
  for (const patch of [
    { id: 'c'.repeat(32) }, { text: '替换已经读到的内容' }, { text: null },
    { responseMode: 'degraded' }, { after: '附加文字' }, { listVersion: 2 },
    { units: [] }, { units: [{ ...unit, monthlyRentFen: 1 }] }, { unitIds: ['22'] },
  ]) {
    const changed = { ...answer, ...patch }
    assert.equal(matches({ ...next, messages: [...current.messages, question, changed],
      lastRun: { runId: changed.id } }), false, JSON.stringify(patch))
  }
  const newer = { ...answer, id: 'f'.repeat(32), text: '另一次搜索', listVersion: 4,
    units: [{ ...unit, monthlyRentFen: 240000, revision: 2 }] }
  const later = { ...next, version: 10, listVersion: 4, units: newer.units,
    messages: [...next.messages, { ...question, id: 'later' }, newer], lastRun: { runId: newer.id } }
  assert.equal(matches(later), true)
  assert.equal(matches({ ...later, messages: [...current.messages, question,
    { ...answer, units: newer.units }, ...later.messages.slice(-2)] }), false)
  assert.equal(turnOutcome(current, later, turn.id, true), 'committed')
})

test('live readback distinguishes atomic degradation, an unobserved replay and a fresh attempt', () => {
  const fallback = { ...answer, text: '暂时不可用', responseMode: 'degraded' }
  const next = { ...view, messages: [...current.messages, question, fallback] }
  const check = observed => matchesRecovery(next, turn.id, current, observed)
  assert.equal(check({ runId, prefix: fallback.text, degraded: true }), true)
  assert.equal(check({ runId, prefix: '暂时', degraded: true }), false)
  assert.equal(check({ runId, prefix: fallback.text, degraded: false }), false)
  assert.equal(check({ runId: 'f'.repeat(32), prefix: '' }), false)
  assert.equal(check({ prefix: '' }), true)
  assert.equal(matchesRecovery(next, turn.id), true)
  assert.equal(matchesRecovery({ ...next, lastRun: { runId: 'f'.repeat(32) } }, turn.id), false)
  assert.equal(matchesRecovery({ ...next, messages: [question] }, turn.id), false)
})

test('hard reload validates saved card identity without keeping a preview in tab storage', async () => {
  const next = { ...view, messages:[...current.messages, question, answer], pendingRun:false }
  const replay = candidate => run(packet(1, 'completed', { action:'sync', view:candidate }, 'b'.repeat(32)))
  const other = { ...unit, unitId:'22', monthlyRentFen:250000 }
  const pair = { ...answer, comparison:[unit,other], comparisonIds:['11','22'], units:undefined,
    unitIds:undefined, listVersion:undefined }
  const result = row => ({ ...next, messages:[...current.messages, question, row] })
  assert.equal(matchesRecovery(next, turn.id), true)
  assert.equal(matchesRecovery(result(pair), turn.id), true)
  const later = { ...next, listVersion:4, units:[other], lastRun:{runId:'later'},
    messages:[...next.messages, { ...question, id:'later-q' }, { ...answer, id:'later', listVersion:4,
      units:[other], unitIds:['22'] }] }
  assert.equal(matchesRecovery(later, turn.id), true)
  for (const invalid of [
    result({ ...answer, unitIds:['22'] }),
    result({ ...answer, units:[unit,unit], unitIds:['11','11'] }),
    result({ ...answer, listVersion:2 }),
    result({ ...answer, after:'从未展示的补充' }),
    result({ ...answer, units:undefined }),
    result({ ...pair, comparisonIds:['22','11'] }),
    { ...next, units:[other] },
    { ...next, units:[{ ...unit, revision:9 }] },
    { ...next, units:[{ ...unit, monthlyRentFen:1 }] },
    { ...next, messages:[...next.messages, question, answer] },
  ]) {
    assert.equal(matchesRecovery(invalid, turn.id), false)
    await assert.rejects(replay(invalid))
  }
})

test('live terminal cannot attach unbound comparison cards to an otherwise valid answer', async () => {
  const pair = { ...answer, listVersion:undefined, units:undefined, unitIds:undefined,
    comparison:[unit, { ...unit, unitId:'22' }], comparisonIds:['22','11'] }
  const done = { ...completed, action:'compare', view:{ ...view, listVersion:2, messages:[question, pair] } }
  const raw = initial + packet(2, 'answer_delta', head) + packet(3, 'answer_delta', tail)
  await assert.rejects(run(raw + packet(4, 'completed', done)))
  pair.comparisonIds.reverse()
  assert.equal((await run(raw + packet(4, 'completed', done))).view.messages.at(-1).id, runId)
})

test('truncation, wrong UTF-8 and a failed event cannot produce a commit', async () => {
  for (const source of [
    body, body + end.slice(0, -2), body + 'data: {bad payload}\n\n',
    body + packet(5, 'failed', { message: '中断', httpStatus: 503 }) + end,
    Uint8Array.from([...new TextEncoder().encode(body), 0xff, ...new TextEncoder().encode(end)]),
  ]) await assert.rejects(run(source))
})

test('abort releases a live reader without waiting for the server to send more data', async () => {
  const controller = new AbortController()
  let release
  const released = new Promise(resolve => { release = resolve })
  const response = new ReadableStream({
    start(c) { c.enqueue(new TextEncoder().encode(initial + cards + first)) },
    cancel() { release(true) },
  })
  const events = []
  await assert.rejects(run(response, name => {
    events.push(name)
    if (name === 'preview') controller.abort()
  }, controller.signal))
  assert.deepEqual(events, ['progress', 'preview'])
  assert.equal(await released, true)
})

test('an unexpected media type cancels the response stream before accepting any frames', async () => {
  let closed = false
  const source = new ReadableStream({ cancel() { closed = true } })
  await assert.rejects(ask(current, turn, () => assert.fail(), async () =>
    new Response(source, { headers: { 'Content-Type': 'text/event-stream-invalid' } }), 'live'), { status: 0 })
  assert.equal(closed, true)
})
