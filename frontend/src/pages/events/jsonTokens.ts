/**
 * Reads JSON template text as tokens, so it can be re-indented or split into
 * rows without `JSON.parse`. Parsing changes what the text says: an integer
 * above 2^53 comes back rounded, `1e400` becomes null, and the first of two
 * equal keys disappears.
 */

// A string first, so a `${…}` or a bracket inside quotes stays part of it.
const TOKEN = /"[^"\\]*(?:\\.[^"\\]*)*"|\$\{[^}]*\}|[{}[\],:]|[^\s{}[\],:"]+/g

/** The tokens of `text`, which must already be known to be a valid template. */
export function jsonTokens(text: string): string[] {
  return text.match(TOKEN) ?? []
}

/** Two-space indented text, laid out the way `JSON.stringify(value, null, 2)` does. */
export function indentTokens(tokens: readonly string[]): string {
  let out = ''
  let depth = 0
  const newline = () => `\n${'  '.repeat(depth)}`
  tokens.forEach((token, i) => {
    if (token === '{' || token === '[') {
      const closes = tokens[i + 1] === '}' || tokens[i + 1] === ']'
      depth += 1
      out += closes ? token : token + newline()
    } else if (token === '}' || token === ']') {
      const opened = tokens[i - 1] === '{' || tokens[i - 1] === '['
      depth -= 1
      out += opened ? token : newline() + token
    } else if (token === ',') {
      out += token + newline()
    } else if (token === ':') {
      out += ': '
    } else {
      // Strings lose needless escapes, as they always did here; numbers stay as written.
      out += token.startsWith('"') ? JSON.stringify(JSON.parse(token)) : token
    }
  })
  return out
}
