import { readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

function read(path: string): string {
  return readFileSync(resolve(process.cwd(), path), 'utf8')
}

/** Names of the hand-written object types the API modules export. */
function handWrittenTypes(): string[] {
  return ['src/types', 'src/api'].flatMap((dir) =>
    readdirSync(resolve(process.cwd(), dir))
      .filter((file) => file.endsWith('.ts') && !file.endsWith('.test.ts'))
      .filter((file) => file !== 'api.gen.ts' && file !== 'apiDrift.ts')
      .flatMap((file) =>
        [
          ...read(`${dir}/${file}`).matchAll(
            /^export (?:interface (\w+)|type (\w+)(?:<[^=]*>)? = \{)/gm,
          ),
        ].map((match) => (match[1] ?? match[2])!),
      ),
  )
}

describe('API type drift checks', () => {
  it('list every hand-written type that shares a schema name', () => {
    const { components } = JSON.parse(read('../backend/openapi.json')) as {
      components: { schemas: Record<string, unknown> }
    }
    const drift = read('src/types/apiDrift.ts')
    const types = handWrittenTypes()
    expect(types.length).toBeGreaterThan(100)

    const unchecked = types
      .filter((name) => name in components.schemas || `${name}Response` in components.schemas)
      .filter((name) => !new RegExp(`Same\\w*<${name},`).test(drift))

    expect(unchecked).toEqual([])
  })
})
