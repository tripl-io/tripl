/**
 * The Latin letter a shortcut key stands for, on any keyboard layout. `key` is
 * the typed character ('л' on a Russian layout), so matching it alone misses
 * every letter shortcut there; `code` is the physical key ('KeyK'). Falls back
 * to `key` when the code is not a letter key (virtual keyboards, remapped
 * layouts report an empty code).
 */
export function shortcutLetter(event: KeyboardEvent): string {
  const match = /^Key([A-Z])$/.exec(event.code ?? '')
  return match?.[1] ? match[1].toLowerCase() : (event.key ?? '').toLowerCase()
}

/** True for Ctrl/Cmd+K on any keyboard layout. */
export function isPaletteToggle(event: KeyboardEvent): boolean {
  return shortcutLetter(event) === 'k' && (event.metaKey || event.ctrlKey)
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
