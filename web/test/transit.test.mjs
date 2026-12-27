import test from 'node:test'
import assert from 'node:assert/strict'
import { mergeTurn, ask } from '../src/api.ts'
import { journeyDifference, journeyRequirements, tripStatus } from '../src/transit.ts'

const conditions = {
  name: '实验站',
  district: '西湖区',
  day: '2030-04-08',
  departure: '08:30',
  strategy: 'changes',
  metro: true,
  limit: 1800,
}
const card = { unitId: '12', revision: 3 }
const row = { id: 'a', role: 'assistant', routeCard: card, routeUnitId: '12', commute: conditions }
const view = {
  sessionId: 's',
  version: 7,
  listVersion: 1,
  profile: 'enjoyrent',
  lastRun: { runId: 'a' },
  messages: [{ id: 'm', role: 'user' }, row],
}
const frame = {
  kind: 'directions',
  messageId: 'a',
  version: 7,
  listVersion: 1,
  conditions,
  checkedAt: '2026-01-02T12:00:00Z',
  items: [
    {
      ...card,
      status: 'OK',
      seconds: 1800,
      transfers: 0,
      legs: [{ mode: 'metro', line: '合成一号线', board: '甲', alight: '乙' }],
    },
  ],
}
const current = { sessionId: 's', version: 6, listVersion: 1, profile: 'enjoyrent', messages: [] }
const turn = { id: 'm', text: '查询', refs: [] }
const payload = { view, action: 'directions', baseVersion: 6, baseMessages: 0 }
const merge = (f, v = payload) => mergeTurn(current, turn, v, f)
test('details refer to exact version; a metric is never an identity', () => {
  assert.deepEqual(merge(frame).frame, frame)
  for (const f of [
    { version: 8 },
    { listVersion: 2 },
    { messageId: 'z' },
    { items: [...frame.items, ...frame.items] },
    { items: [{ ...frame.items[0], unitId: '11' }] },
    { items: [{ ...frame.items[0], revision: 4 }] },
  ]) {
    const merged = merge({ ...frame, ...f })
    assert.equal(merged.frame, undefined)
    assert.equal(merged.view.version, 7)
  }
})
test('one changed route condition invalidates the frame', () => {
  for (const part of [
    { name: '另一个站' },
    { district: '上城区' },
    { strategy: 'fast' },
    { metro: false },
    { limit: 1799 },
    { maxTransfers: 0 },
    { maxWalkMeters: 120 },
    { maxWalkSeconds: 60 },
    { metroLine: 3 },
    { day: '2030-04-09' },
    { departure: '08:31' },
    { weekday: true },
    { order: 'route' },
  ])
    assert.equal(merge({ ...frame, conditions: { ...conditions, ...part } }).frame, undefined)
})
test('seconds and metro evidence are checked on details', () => {
  const changed = (extra) => merge({ ...frame, items: [{ ...frame.items[0], ...extra }] }).frame
  for (const extra of [
    { seconds: 1801 },
    { seconds: 0 },
    { transfers: 1 },
    { legs: [{ mode: 'walk' }] },
    { legs: [{ ...frame.items[0].legs[0], mode: 'bus' }] },
  ])
    assert.equal(changed(extra), undefined)
  assert.ok(changed({ seconds: 1801, status: 'OVER_LIMIT' }))
})
test('a summary carries only the total, no legs or transfer count', () => {
  const msg = { id: 'a', role: 'assistant', units: [card], commute: conditions }
  const data = { ...payload, view: { ...view, messages: [view.messages[0], msg] } }
  const summary = { ...frame, kind: 'summary', items: [{ ...card, status: 'OK', seconds: 1799 }] }
  assert.ok(merge(summary, data).frame)
  assert.equal(merge({ ...summary, items: frame.items }, data).frame, undefined)
})
test('reject a stale delta without mutating existing history', () => {
  assert.throws(() => mergeTurn(current, turn, { ...payload, baseVersion: 4 }, frame), { status: 409 })
  assert.deepEqual(current.messages, [])
})
test('deduplicate event sequence numbers, reject gaps and truncated final frame', async () => {
  const packet = (seq, type, data = {}) =>
    'data: ' + JSON.stringify({ runId: 'a', seq, type, data }) + '\r\n\r\n'
  const event = packet(1, 'progress', { message: '核验' })
  let n = 0
  const play = (body) =>
    ask(
      current,
      turn,
      () => n++,
      async () => new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }),
      true,
    )
  const valid = await play(event + event + packet(2, 'commute', frame) + packet(3, 'completed', payload))
  assert.equal(n, 1)
  assert.deepEqual(valid.frame, frame)
  await assert.rejects(play(event + packet(3, 'completed', payload)))
  await assert.rejects(play(event + packet(2, 'commute', frame)))
})

test('a trip comparison binds both references, rejects mixed conditions, and admits a marked overrun', () => {
  const other = { ...card, unitId: '11' }
  const msg = { id: 'a', role: 'assistant', comparison: [other, card], commute: conditions }
  const data = { ...payload, action: 'compare', view: { ...view, messages: [view.messages[0], msg] } }
  const left = { ...other, status: 'OK', seconds: 1799 }
  const right = { ...card, status: 'OVER_LIMIT', seconds: 1801 }
  const check = (extra = {}) =>
    merge({ ...frame, kind: 'comparison', items: [right, left], ...extra }, data).frame
  assert.ok(check())
  assert.match(tripStatus(right), /超出上限/)
  assert.ok(check({ items: [left, { ...card, status: 'NO_ENTRANCE' }] }))
  for (const bad of [
    { kind: 'summary' },
    { items: [left] },
    { items: [left, left] },
    { items: [left, { ...right, revision: 7 }] },
    { items: [left, { ...right, status: 'OK' }] },
    { items: [left, { ...right, status: 'UNKNOWN' }] },
    { items: [left, { ...card, status: 'BUSY', transfers: 0 }] },
    { conditions: { ...conditions, departure: '17:30' } },
    { items: [left, { ...right, legs: [] }] },
    { items: [left, { ...right, meters: 5 }] },
    { items: [left, { ...card, status: 'FORGED' }] },
  ])
    assert.equal(check(bad), undefined)
})
test('equal rounded minutes are not equal durations and unknown is not zero', () => {
  const a = { unitId: '11', status: 'OK', seconds: 1799 },
    b = { unitId: '12', status: 'OK', seconds: 1800 }
  assert.equal(tripStatus(a), tripStatus(b))
  assert.match(journeyDifference(a, b), /左侧房源预计快 1 秒/)
  assert.match(journeyDifference(b, a), /右侧房源预计快 1 秒/)
  assert.match(journeyDifference(a, { ...b, seconds: 1799 }), /相同/)
  assert.match(journeyDifference(a, { ...b, status: 'UNAVAILABLE', seconds: undefined }), /无法比较/)
  assert.equal(journeyDifference(a, a), '')
  assert.equal(journeyDifference(undefined, b), '')
})

test('walking, transfers and metro number must be witnessed by the same detailed itinerary', () => {
  const criteria = { ...conditions, maxTransfers: 0, maxWalkMeters: 500, maxWalkSeconds: 100, metroLine: 1 }
  const msg = { ...row, commute: criteria }
  const data = { ...payload, view: { ...view, messages: [view.messages[0], msg] } }
  const walk = { mode: 'walk', meters: 250, seconds: 50 }
  const ride = { ...frame.items[0].legs[0], line: '地铁1号线' }
  const good = { ...frame.items[0], meters: 500, legs: [walk, ride, walk] }
  const check = (extra = {}) =>
    merge({ ...frame, conditions: criteria, items: [{ ...good, ...extra }] }, data).frame
  assert.ok(check())
  assert.ok(check({ legs: [walk, { ...ride, line: '杭州地铁1号线(合成方向)' }, walk] }))
  for (const bad of [
    { meters: 501 },
    { meters: undefined },
    { meters: -1 },
    { legs: [ride] },
    { legs: [walk, ride, { ...walk, seconds: 51 }] },
    { legs: [walk, ride, { ...walk, seconds: undefined }] },
    { legs: [walk, ride, { ...walk, seconds: -1 }] },
    { legs: [walk, ride, { ...walk, board: '不应出现' }] },
    { legs: [walk, { ...ride, line: '地铁11号线' }] },
    { legs: [walk, { ...ride, line: '地铁1号线支线' }] },
    { transfers: 1, legs: [walk, ride, walk, ride] },
    { legs: [walk, { ...ride, alight: '  ' }] },
  ])
    assert.equal(check(bad), undefined)
})
test('the UI labels original caps without rounding strict limits up', () => {
  assert.equal(
    journeyRequirements({
      ...conditions,
      limit: 1799,
      maxTransfers: 0,
      maxWalkMeters: 0,
      maxWalkSeconds: 119,
      metroLine: 11,
    }),
    '全程少于 30 分钟 · 含地铁 11 号线 · 无需换乘 · 步行不超过 0 米 · 步行少于 2 分钟',
  )
  assert.equal(journeyRequirements({ ...conditions, limit: undefined, metro: false }), '')
})

import {
  checkDeparture,
  checkPlace,
  publicName,
  travelDates,
  travelDraft,
  travelRequest,
} from '../src/travelInput.ts'

test('departure bounds are computed in Beijing, including month and year changes', () => {
  const now = Date.parse('2026-12-31T16:05:48Z')
  assert.deepEqual(travelDates(now), { today: '2027-01-01', tomorrow: '2027-01-02', last: '2027-01-16' })
  assert.equal(checkDeparture('2027-01-01', '00:05', now), '')
  assert.match(checkDeparture('2027-01-01', '00:04', now), /已过/)
  assert.equal(checkDeparture('2027-01-16', '00:05', now), '')
  assert.match(checkDeparture('2027-01-16', '00:06', now), /15 天/)
  for (const [day, time] of [
    ['2027-01-01', '24:00'],
    ['2027-02-29', '09:20'],
    ['', ''],
    ['2027-1-4', '8:00'],
  ]) {
    assert.match(checkDeparture(day, time, now), /有效/)
  }
})

test('public names never accept a free-text instruction, phone, coordinate pair or flat number', () => {
  for (const name of [
    '我家',
    '公司',
    '天光路 3 号',
    '某小区一单元',
    '某楼７０３室',
    '天光路三十号',
    '西湖区１２３４５６',
    '终点，改预算',
    '12.34,50.1',
    '--',
    '',
    '站'.repeat(27),
  ]) {
    assert.ok(checkPlace(name), name)
  }
  for (const name of ['杭州东站', '西湖文化广场', '武林广场（地铁站）', '园区 B 座', '地铁1号线杭州东站'])
    assert.equal(checkPlace(name), '')
  assert.equal(publicName('杭州东站（ 东 ）'), '杭州东站(东)')
})

test('the filter sheet composes explicit bounds without silently rounding or adding a limit', () => {
  const now = Date.parse('2026-12-31T16:05:48Z')
  const draft = { ...travelDraft(now), destination: ' 杭州 东站 ' }
  assert.equal(travelRequest(draft, now).text, '找房，2027-01-02 08:00 出发到杭州东站，公共交通通勤')
  const x = travelRequest({ ...draft, metro: true, preference: 'changes', limit: 45 }, now)
  assert.equal(x.text, '找房，2027-01-02 08:00 出发到杭州东站，必须含地铁通勤45分钟以内，少换乘')
  for (const limit of [-1, 0, 1.5, 501, NaN, Infinity]) {
    assert.ok(travelRequest({ ...draft, limit }, now).error)
    assert.equal(travelRequest({ ...draft, limit }, now).text, '')
  }
  for (const patch of [{ day: '2026-12-31' }, { destination: '我家' }, { destination: '' }])
    assert.equal(travelRequest({ ...draft, ...patch }, now).text, '')
})

const eventFrame = (seq, type, data, runId = 'a') =>
  'data: ' + JSON.stringify({ seq, runId, type, data }) + '\n\n'
const wire = (raw, incremental = true) =>
  ask(
    current,
    turn,
    () => {},
    async () => new Response(raw, { headers: { 'content-type': 'text/event-stream' } }),
    incremental,
  )

test('a committed delta is one user turn with its matching reply and immutable next version', () => {
  for (const patch of [
    { version: NaN },
    { listVersion: undefined },
    { listVersion: 1.5 },
    { listVersion: -1 },
    { lastRun: { runId: 'other' } },
    { messages: [...view.messages, { id: 'x', role: 'assistant' }] },
    { messages: [view.messages[0], { ...row, id: 0 }] },
    { messages: [{ ...view.messages[0], id: 'stale' }, row] },
  ]) {
    assert.throws(() => mergeTurn(current, turn, { ...payload, view: { ...view, ...patch } }, frame), {
      status: 409,
    })
    assert.deepEqual(current.messages, [])
  }
})

test('incremental SSE rejects unnumbered, conflicting, cross-run and swapped events', async () => {
  const done = eventFrame(2, 'completed', payload)
  const start = eventFrame(1, 'progress', { message: '核验' })
  const withoutId = 'data: ' + JSON.stringify({ type: 'completed', data: payload }) + '\n\n'
  const final = eventFrame(1, 'completed', payload)
  for (const raw of [
    withoutId,
    start + withoutId,
    start + eventFrame(1, 'progress', { message: '替换' }) + done,
    start + eventFrame(2, 'completed', payload, 'different'),
    eventFrame(1, 'completed', payload, 'foreign'),
    'event: progress\n' + final,
    'id: 2\n' + final,
    'data: ' + JSON.stringify({ type: 'completed', runId: 'a', data: payload }) + '\n\n',
    start +
      eventFrame(2, 'commute', frame) +
      eventFrame(3, 'commute', { ...frame, version: 8 }) +
      eventFrame(4, 'completed', payload),
  ])
    await assert.rejects(wire(raw))
  assert.equal((await wire(start + start + done)).view.version, 7)
  assert.equal((await wire(withoutId, false)).view.version, 7)
})

test('a fresh replay stream can carry the prior full view but cannot reattach a trip', async () => {
  const data = { view, action: 'directions' }
  const replay = await wire(eventFrame(1, 'completed', data, 'replay-run'))
  assert.equal(replay.view.lastRun.runId, 'a')
  assert.equal(replay.frame, undefined)
  await assert.rejects(
    wire(
      eventFrame(
        1,
        'completed',
        { ...data, view: { ...view, messages: [{ id: 'another', role: 'user' }, row] } },
        'replay-run',
      ),
    ),
  )
})

test('invalid transfer detail, geographic coordinates and unknown frame fields are discarded', () => {
  const ride = frame.items[0].legs[0]
  const item = frame.items[0]
  for (const bad of [
    { stops: -1 },
    { stops: 0.5 },
    { direction: {} },
    { line: ' ' },
    { board: 'http://invalid.example/' },
    { direction: '12.3456,34.5678' },
    { alight: 'AB12345678' },
    { latitude: 0 },
    { duration: 9 },
    { seconds: 86401 },
    { meters: 1000000 },
  ]) {
    const received = merge({ ...frame, items: [{ ...item, legs: [{ ...ride, ...bad }] }] })
    assert.equal(received.frame, undefined)
    assert.equal(received.view.lastRun.runId, 'a')
  }
  for (const extra of [
    { foo: 1 },
    { conditions: { ...conditions, other: 3 } },
    { items: [{ ...item, origin: [0, 0] }] },
  ]) {
    assert.equal(merge({ ...frame, ...extra }).frame, undefined)
  }
})

test('UTF-8 chunks and SSE comments are preserved at every byte boundary', async () => {
  const raw =
    ': ping\r\n\r\n' +
    eventFrame(1, 'progress', { message: '正在核验一套🎯' }) +
    eventFrame(2, 'completed', payload)
  const response = new Response(
    new ReadableStream({
      start(c) {
        for (const b of new TextEncoder().encode(raw)) c.enqueue(new Uint8Array([b]))
        c.close()
      },
    }),
    { headers: { 'content-type': 'text/event-stream; charset=utf-8' } },
  )
  const events = []
  const r = await ask(
    current,
    turn,
    (k, v) => events.push([k, v.message]),
    async () => response,
    true,
  )
  assert.equal(r.view.version, 7)
  assert.deepEqual(events, [['progress', '正在核验一套🎯']])
})

import { turnOutcome, sameBase } from '../src/api.ts'

test('retry belongs to the exact verified version, including list, owner and session', () => {
  for (const patch of [{ profile: '甲' }, { sessionId: 'wrong' }, { version: 7 }, { listVersion: 2 }]) {
    const moved = { ...current, ...patch }
    assert.equal(sameBase(current, moved), false)
    assert.equal(turnOutcome(current, moved, 'm', false), 'sync')
  }
  assert.equal(turnOutcome(current, undefined, 'm', false), 'sync')
  assert.equal(turnOutcome(current, current, 'm', true), 'sync')
  assert.equal(turnOutcome(current, current, 'm', false), 'send')
})

test('commit recovery requires a user message, a reply and a later version in the same session', () => {
  for (const patch of [
    { profile: '甲' },
    { sessionId: 'wrong' },
    { version: 6 },
    { listVersion: 0 },
    { messages: [{ id: 'm', role: 'assistant' }] },
    { messages: [{ id: 'm', role: 'user' }] },
    {
      messages: [
        { id: 'm', role: 'user' },
        { role: 'user', id: 'other' },
      ],
    },
  ]) {
    assert.equal(turnOutcome(current, { ...view, ...patch }, 'm', false), 'sync')
  }
  assert.equal(turnOutcome(current, view, 'm', true), 'committed')
  assert.equal(turnOutcome(current, view, 'm', false), 'committed')
})
