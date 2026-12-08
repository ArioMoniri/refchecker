import { describe, it, expect, afterEach } from 'vitest'
import { isEventInside } from './clickOutside'

afterEach(() => { document.body.innerHTML = '' })

/** Dispatch a mousedown on `target` and report what a document listener sees. */
function mousedownSeenByDocument(target, panel) {
  let seen = null
  const onDown = (e) => {
    seen = { inside: isEventInside(e, panel), contains: panel.contains(e.target) }
  }
  document.addEventListener('mousedown', onDown)
  target.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }))
  document.removeEventListener('mousedown', onDown)
  return seen
}

describe('isEventInside', () => {
  it('tells a click inside the panel from one outside it', () => {
    const panel = document.createElement('div')
    const child = document.createElement('span')
    const outside = document.createElement('span')
    panel.appendChild(child)
    document.body.append(panel, outside)
    expect(mousedownSeenByDocument(child, panel).inside).toBe(true)
    expect(mousedownSeenByDocument(outside, panel).inside).toBe(false)
  })

  it('counts a click as inside when the clicked item removes itself first', () => {
    // Choosing a model in the list closes the list, so by the time the
    // Settings window's document listener runs the option is detached. A
    // `contains` check then reads it as an outside click and closes Settings.
    const panel = document.createElement('div')
    const list = document.createElement('ul')
    const option = document.createElement('li')
    list.appendChild(option)
    panel.appendChild(list)
    document.body.appendChild(panel)
    option.addEventListener('mousedown', () => list.remove())

    const seen = mousedownSeenByDocument(option, panel)
    expect(option.isConnected).toBe(false)
    expect(seen.contains).toBe(false)   // the old check: panel would close
    expect(seen.inside).toBe(true)      // the fix: it stays open
  })

  it('handles a missing element or event', () => {
    expect(isEventInside(null, document.body)).toBe(false)
    expect(isEventInside(new Event('mousedown'), null)).toBe(false)
  })
})
