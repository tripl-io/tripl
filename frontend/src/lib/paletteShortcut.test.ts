// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { isPaletteToggle, paletteBelongsToField, shortcutLetter } from './paletteShortcut'

function key(init: KeyboardEventInit): KeyboardEvent {
  return new KeyboardEvent('keydown', init)
}

describe('shortcutLetter', () => {
  it('maps a Cyrillic layout through the physical key', () => {
    expect(shortcutLetter(key({ key: 'л', code: 'KeyK' }))).toBe('k')
  })

  it('keeps the typed letter on Dvorak', () => {
    expect(shortcutLetter(key({ key: 'k', code: 'KeyV' }))).toBe('k')
  })

  it('keeps the typed letter on AZERTY', () => {
    expect(shortcutLetter(key({ key: 'a', code: 'KeyQ' }))).toBe('a')
  })

  it('lowercases the typed letter', () => {
    expect(shortcutLetter(key({ key: 'K', code: 'KeyK' }))).toBe('k')
  })

  it('falls back to the typed key when the code is empty', () => {
    expect(shortcutLetter(key({ key: 'K', code: '' }))).toBe('k')
    expect(shortcutLetter(key({ key: '/', code: 'Slash' }))).toBe('/')
  })
})

describe('isPaletteToggle', () => {
  it('accepts Ctrl+K and Cmd+K', () => {
    expect(isPaletteToggle(key({ key: 'k', ctrlKey: true }))).toBe(true)
    expect(isPaletteToggle(key({ key: 'k', metaKey: true }))).toBe(true)
  })

  it('accepts Ctrl+K on a Cyrillic layout', () => {
    expect(isPaletteToggle(key({ key: 'л', code: 'KeyK', ctrlKey: true }))).toBe(true)
  })

  it('rejects a bare K and Ctrl+Alt+K (AltGr)', () => {
    expect(isPaletteToggle(key({ key: 'k' }))).toBe(false)
    expect(isPaletteToggle(key({ key: 'k', ctrlKey: true, altKey: true }))).toBe(false)
  })
})

describe('paletteBelongsToField', () => {
  function inside(html: string, selector: string): HTMLElement {
    const host = document.createElement('div')
    host.innerHTML = html
    return host.querySelector(selector) as HTMLElement
  }

  it('is true for textarea, contenteditable and CodeMirror', () => {
    expect(paletteBelongsToField(inside('<textarea></textarea>', 'textarea'))).toBe(true)
    expect(paletteBelongsToField(inside('<div contenteditable="true"><b>x</b></div>', 'b'))).toBe(
      true,
    )
    expect(paletteBelongsToField(inside('<div class="cm-editor"><i>x</i></div>', 'i'))).toBe(true)
  })

  it('is false for a plain input and for a non-element target', () => {
    expect(paletteBelongsToField(inside('<input />', 'input'))).toBe(false)
    expect(paletteBelongsToField(null)).toBe(false)
    expect(paletteBelongsToField(window)).toBe(false)
  })
})
