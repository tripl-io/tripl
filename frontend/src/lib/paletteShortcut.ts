/**
 * The Latin letter a shortcut key stands for, on any keyboard layout. `key` is
 * the typed character ('л' on a Russian layout), so matching it alone misses
 * every letter shortcut there; `code` is the physical key ('KeyK'). A typed
 * Latin letter wins (Dvorak, Colemak and AZERTY move letters to other physical
 * keys); `code` is used only when the typed character is not a Latin letter.
 */
export function shortcutLetter(event: KeyboardEvent): string {
  const typed = (event.key ?? '').toLowerCase()
  if (/^[a-z]$/.test(typed)) return typed
  const match = /^Key([A-Z])$/.exec(event.code ?? '')
  return match?.[1] ? match[1].toLowerCase() : typed
}

/**
 * True for Ctrl/Cmd+K on any keyboard layout. Alt is excluded: Windows reports
 * AltGr as Ctrl+Alt, and AltGr+K types a character on some layouts.
 */
export function isPaletteToggle(event: KeyboardEvent): boolean {
  return shortcutLetter(event) === 'k' && (event.metaKey || event.ctrlKey) && !event.altKey
}

/**
 * Where the field keeps Ctrl+K for itself (a multi-line or rich editor). The
 * shortcut is still swallowed there, or the browser focuses its address bar;
 * it just does not open the palette over text being written.
 */
export function paletteBelongsToField(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    target.closest('textarea, [contenteditable="true"], .cm-editor') !== null
  )
}
