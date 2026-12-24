import { readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

function read(path: string): string {
  return readFileSync(resolve(process.cwd(), path), 'utf8')
}

/** The hand-written object types the API modules export, with their own fields. */
function handWrittenTypes(): { name: string; fields: string[] }[] {
  return ['src/types', 'src/api'].flatMap((dir) =>
    readdirSync(resolve(process.cwd(), dir))
      .filter((file) => file.endsWith('.ts') && !file.endsWith('.test.ts'))
      .filter((file) => file !== 'api.gen.ts' && file !== 'apiDrift.ts')
      .flatMap((file) => {
        const source = ts.createSourceFile(file, read(`${dir}/${file}`), ts.ScriptTarget.Latest, true)
        return source.statements.flatMap((statement) => {
          const exported =
            ts.canHaveModifiers(statement) &&
            ts.getModifiers(statement)?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword)
          if (!exported) return []
          let members: ts.NodeArray<ts.TypeElement>
          if (ts.isInterfaceDeclaration(statement)) members = statement.members
          else if (ts.isTypeAliasDeclaration(statement) && ts.isTypeLiteralNode(statement.type))
            members = statement.type.members
          else return []
          const fields = members.flatMap((m) => (m.name ? [m.name.getText(source)] : []))
          return [{ name: statement.name.text, fields }]
        })
      }),
  )
}

const signature = (fields: string[]) => [...fields].sort().join()

// Types that only happen to have the same fields as some schema.
const COINCIDENCES: string[] = []

describe('API type drift checks', () => {
  it('list every hand-written type that shares a schema name or its exact fields', () => {
    const { components } = JSON.parse(read('../backend/openapi.json')) as {
      components: { schemas: Record<string, { properties?: Record<string, unknown> }> }
    }
    const shapes = new Set(
      Object.values(components.schemas)
        .filter((schema) => schema.properties)
        .map((schema) => signature(Object.keys(schema.properties!))),
    )
    const drift = read('src/types/apiDrift.ts')
    const types = handWrittenTypes()
    expect(types.length).toBeGreaterThan(100)

    const unchecked = types
      .filter(
        ({ name, fields }) =>
          name in components.schemas ||
          `${name}Response` in components.schemas ||
          shapes.has(signature(fields)),
      )
      .map(({ name }) => name)
      .filter((name) => !COINCIDENCES.includes(name))
      .filter((name) => !new RegExp(`Same\\w*<${name},`).test(drift))

    expect(unchecked).toEqual([])
  })
})
