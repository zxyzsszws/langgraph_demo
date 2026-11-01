/**
 * Markdown rendering.
 *
 * Three rules learned the hard way, all encoded here so the components do not
 * have to rediscover them:
 *
 * 1. **Close dangling code fences while streaming.** When the model has just
 *    typed ``` and not the closing one, marked treats *everything after it*
 *    as code -- tables and lists silently disappear mid-stream.
 * 2. **Always sanitize.** marked keeps raw HTML by design, so a model reply
 *    containing `<img onerror=...>` would execute.
 * 3. **Fall back to plain text on failure.** A rendering crash must never
 *    blank out a reply.
 */
import { marked } from 'marked'
import DOMPurify from 'dompurify'

/** Minimal HTML escape, used by the plain-text fallback and components. */
export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[c]))
}

/**
 * Append a closing fence when the count is odd.
 *
 * Exported for tests: this is the single most bug-prone line in the renderer.
 */
export function closeFences(text) {
  const n = (text.match(/```/g) || []).length
  return n % 2 === 1 ? text + '\n```' : text
}

/** Fallback renderer used when marked is unavailable or throws. */
export function renderPlain(s) {
  let out = esc(s)
  out = out.replace(
    /```(\w*)\n?([\s\S]*?)```/g,
    (_, _lang, code) => `<pre><code>${code.replace(/\n$/, '')}</code></pre>`
  )
  out = out.replace(/`([^`\n]+)`/g, '<code>$1</code>')
  return out
}

/** Render markdown to sanitized HTML. Never throws. */
export function renderText(s) {
  if (!s) return ''
  try {
    return DOMPurify.sanitize(marked.parse(closeFences(s)), {
      ADD_ATTR: ['target'],
    })
  } catch (e) {
    console.warn('markdown render failed, falling back to plain text:', e)
    return renderPlain(s)
  }
}

/**
 * Whether the chat area should be scrolled down.
 *
 * `force` pins to the bottom (new message); otherwise only auto-scroll when
 * the user is already near the bottom, so reading history is not interrupted
 * by incoming tokens.
 */
export function shouldStick(metrics, force, tolerance = 220) {
  if (force) return true
  const { scrollHeight, scrollTop, clientHeight } = metrics
  return scrollHeight - scrollTop - clientHeight < tolerance
}
