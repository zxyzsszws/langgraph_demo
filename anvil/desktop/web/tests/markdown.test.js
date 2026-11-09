/**
 * Markdown rendering tests.
 *
 * Highlights two behaviours that are easy to regress:
 * - an unclosed ``` during streaming swallows the rest of the message
 * - raw HTML from the model must be sanitized
 */
import { describe, expect, it } from 'vitest'
import { closeFences, esc, renderPlain, renderText, shouldStick } from '../src/lib/markdown.js'

describe('closeFences', () => {
  it('leaves balanced fences alone', () => {
    const text = '```js\ncode\n```'
    expect(closeFences(text)).toBe(text)
  })

  it('closes a dangling fence', () => {
    expect(closeFences('```js\ncode')).toBe('```js\ncode\n```')
  })

  it('closes only when the count is odd', () => {
    expect(closeFences('a ``` b ``` c ```')).toBe('a ``` b ``` c ```\n```')
  })
})

describe('renderText', () => {
  it('renders markdown', () => {
    expect(renderText('**bold**')).toContain('<strong>bold</strong>')
  })

  it('renders a table', () => {
    const html = renderText('| a | b |\n|---|---|\n| 1 | 2 |')
    expect(html).toContain('<table')
    expect(html).toContain('<td>1</td>')
  })

  it('renders a partial fence without swallowing later text', () => {
    // Regression: an unclosed fence used to turn everything after it into code
    const html = renderText('```js\nconst a = 1')
    expect(html).toContain('<pre')
  })

  it('strips dangerous HTML', () => {
    const html = renderText('<img src=x onerror="alert(1)">')
    expect(html).not.toContain('onerror')
  })

  it('strips script tags', () => {
    expect(renderText('<script>alert(1)</script>')).not.toContain('<script')
  })

  it('returns empty string for empty input', () => {
    expect(renderText('')).toBe('')
    expect(renderText(null)).toBe('')
  })
})

describe('renderPlain', () => {
  it('escapes HTML', () => {
    expect(renderPlain('<b>x</b>')).toContain('&lt;b&gt;')
  })

  it('keeps code blocks', () => {
    expect(renderPlain('```\ncode\n```')).toContain('<pre><code>code</code></pre>')
  })
})

describe('esc', () => {
  it('escapes the five HTML specials', () => {
    expect(esc(`<>&"'`)).toBe('&lt;&gt;&amp;&quot;&#39;')
  })

  it('handles null', () => {
    expect(esc(null)).toBe('')
  })
})

describe('shouldStick', () => {
  const near = { scrollHeight: 1000, scrollTop: 780, clientHeight: 200 }
  const far = { scrollHeight: 1000, scrollTop: 100, clientHeight: 200 }

  it('forces when asked', () => {
    expect(shouldStick(far, true)).toBe(true)
  })

  it('sticks when near the bottom', () => {
    expect(shouldStick(near, false)).toBe(true)
  })

  it('does not yank the user down while reading history', () => {
    expect(shouldStick(far, false)).toBe(false)
  })
})
