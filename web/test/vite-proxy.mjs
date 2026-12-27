// node --test test/vite-proxy.mjs
// Exercise the installed main-site proxy with a disposable synthetic upstream.
// The developer gateway and all signed-in sites are deliberately unreachable.
import test from 'node:test'
import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { fileURLToPath } from 'node:url'

const main = new URL('../../../enjoy-rent/frontend-user/', import.meta.url)
const vite = await import(new URL('node_modules/vite/dist/node/index.js', main))
const listen = async server => {
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return 'http://127.0.0.1:' + server.address().port
}
const close = server => {
  server.closeAllConnections()
  server.close()
}
const prefix = '/api/agent/v1'
const session = prefix + '/sessions/synthetic'

test('main-site Vite flushes previews and verified text before terminal and propagates disconnect', { timeout: 18000 }, async t => {
  const previous = process.env.ENJOY_BACKEND_PORT
  process.env.ENJOY_BACKEND_PORT = '24100'
  let config
  try {
    config = await vite.loadConfigFromFile(
      { command: 'serve', mode: 'm74-probe' }, fileURLToPath(new URL('vite.config.ts', main)),
      fileURLToPath(main), 'silent', undefined, 'native',
    )
  } finally {
    if (previous === undefined) delete process.env.ENJOY_BACKEND_PORT
    else process.env.ENJOY_BACKEND_PORT = previous
  }
  const rules = config.config.server.proxy
  assert.equal(Object.keys(rules).find(key => session.startsWith(key)), prefix)
  const route = rules[prefix]
  assert.deepEqual(route, { target: 'http://127.0.0.1:24100', changeOrigin: false })
  const requests = []
  let pending, terminal = false, disconnected
  const closed = new Promise(resolve => { disconnected = resolve })
  const upstream = createServer(async (req, res) => {
    let raw = ''
    for await (const chunk of req) raw += chunk
    const request = { path: req.url, method: req.method, host: req.headers.host, raw }
    requests.push(request)
    if (req.url === session + '/runs' && JSON.parse(raw).command !== 'stop') {
      pending = res
      res.on('close', () => { if (!res.writableFinished) disconnected(true) })
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no',
      })
      res.write('event: preview\ndata: {"readOnly":true}\n\n')
      // The downstream test explicitly permits each next frame after receipt.
      return
    }
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end('{}')
  })
  const target = await listen(upstream)
  t.after(() => close(upstream))
  const dev = await vite.createServer({
    root: fileURLToPath(new URL('./', import.meta.url)), appType: 'custom',
    configFile: false, envFile: false, logLevel: 'silent',
    cacheDir: fileURLToPath(new URL('../test-results/m74-vite-cache', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: {
      middlewareMode: true, hmr: false, watch: null,
      proxy: { [prefix]: { ...route, target } },
    },
  })
  t.after(() => dev.close())
  const server = createServer(dev.middlewares)
  const origin = await listen(server)
  t.after(() => close(server))
  const call = (path, body, signal = AbortSignal.timeout(4500)) => fetch(origin + path, {
    method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json' },
    signal, redirect: 'error', body: body && JSON.stringify(body),
  })
  const run = { streamFormat: 'live', clientMessageId: 'mock-message' }
  const result = await call(session + '/runs', run)
  assert.equal(result.status, 200)
  assert.equal(result.headers.get('x-accel-buffering'), 'no')
  assert.match(result.headers.get('content-type'), /^text\/event-stream/)
  const reader = result.body.pipeThrough(new TextDecoderStream()).getReader()
  const frame = async () => {
    let text = ''
    while (!text.endsWith('\n\n')) {
      const result = await reader.read()
      assert.equal(result.done, false)
      text += result.value
    }
    return text
  }
  assert.match(await frame(), /^event: preview/)
  assert.equal(terminal, false)
  pending.write('event: answer_delta\ndata: {"text":"已核验的模拟片段"}\n\n')
  assert.match(await frame(), /^event: answer_delta/)
  assert.equal(terminal, false)
  terminal = true
  pending.end('event: completed\ndata: {}\n\n')
  assert.match(await frame(), /^event: completed/)
  assert.equal((await reader.read()).done, true)
  const controller = new AbortController()
  const second = await call(session + '/runs', run, AbortSignal.any([controller.signal, AbortSignal.timeout(4500)]))
  await second.body.getReader().read()
  controller.abort()
  const deadline = AbortSignal.timeout(4500)
  const released = await Promise.race([closed, new Promise(resolve => deadline.addEventListener('abort', () => resolve(false)))])
  assert.equal(released, true)
  const stop = { command: 'stop', clientMessageId: 'mock-message', runId: 'mock-run' }
  await (await call(session + '/runs', stop)).json()
  await (await call(session + '?pending=mock-message')).json()
  assert.deepEqual(requests.map(r => [r.method, r.path]), [
    ['POST', session + '/runs'], ['POST', session + '/runs'],
    ['POST', session + '/runs'], ['GET', session + '?pending=mock-message'],
  ])
  assert.ok(requests.every(r => r.host === new URL(origin).host))
  assert.deepEqual(JSON.parse(requests[2].raw), stop)
  console.log('Vite', vite.version, 'preview -> ACK -> text -> ACK -> terminal; client abort reached upstream')
})
