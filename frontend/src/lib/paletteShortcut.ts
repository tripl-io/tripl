/**
 * True for Ctrl/Cmd+K on any keyboard layout. `key` is the typed character
 * ('л' on a Russian layout), so it alone misses the shortcut and the browser's
 * own Ctrl+K search opens; `code` is the physical key.
 */
export function isPaletteToggle(event: KeyboardEvent): boolean {
  return (
    (event.code === 'KeyK' || event.key === 'k' || event.key === 'K') &&
    (event.metaKey || event.ctrlKey)
  )
}
