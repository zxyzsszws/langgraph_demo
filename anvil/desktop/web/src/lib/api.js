/**
 * API client.
 *
 * All HTTP goes through here so the error shape is consistent: the server
 * returns `{error: {kind, message}}` on failure and callers get a plain
 * `Error` carrying that message. Previously each call site parsed it
 * differently and some ended up showing `undefined`.
 */

async function request(method, path, body, signal) {
  const opts = { method, headers: {}, signal }
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(body)
  }
  const resp = await fetch(path, opts)

  if (!resp.ok) {
    let message = resp.statusText || `HTTP ${resp.status}`
    try {
      const data = await resp.json()
      message = data?.error?.message || message
    } catch {
      /* body was not JSON; keep the status text */
    }
    const err = new Error(message)
    err.status = resp.status
    throw err
  }
  if (resp.status === 204) return null
  return resp.json()
}

export const api = {
  get: (p, signal) => request('GET', p, undefined, signal),
  post: (p, body, signal) => request('POST', p, body ?? {}, signal),
  patch: (p, body, signal) => request('PATCH', p, body ?? {}, signal),
  del: (p, signal) => request('DELETE', p, undefined, signal),
}

/**
 * Parse one SSE chunk into `{type, data}` events.
 *
 * The server sends the type on an `event:` line and the payload on `data:`,
 * e.g.
 *
 *     event: tool_start
 *     data: {"call_id": "...", "name": "read"}
 *
 * Reading only `data:` yields objects with no `type`, which silently drops
 * every event -- tool cards then never render. So the `event:` line is
 * required, not optional.
 *
 * Returns `{events, rest}` where `rest` is the incomplete tail to prepend to
 * the next chunk: chunk boundaries can split anywhere, including mid-line.
 */
export function parseSSE(chunk, rest = '') {
  const raw = rest + chunk
  const blocks = raw.split('\n\n')
  const tail = blocks.pop() ?? ''
  const events = []

  for (const block of blocks) {
    let eventName = ''
    const dataLines = []

    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim())
      }
      // Comments (`: ping`) and unknown fields are ignored on purpose.
    }

    if (!dataLines.length) continue
    const payload = dataLines.join('\n')
    if (!payload) continue

    let data
    try {
      data = JSON.parse(payload)
    } catch {
      console.warn('bad SSE payload:', payload.slice(0, 120))
      continue
    }
    events.push({ type: eventName, data })
  }

  return { events, rest: tail }
}
