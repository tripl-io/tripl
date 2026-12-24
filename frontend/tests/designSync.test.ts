import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

// `tsc -b` checks the exports of .ds-entry.tsx. These cover what it cannot: the
// design-sync config and converter are read only when someone runs a sync.
function read(path: string): string {
  return readFileSync(resolve(process.cwd(), path), 'utf8')
}

describe('design-sync inputs', () => {
  it('map every component to a source file that still declares it', () => {
    const { componentSrcMap } = JSON.parse(read('../.design-sync/config.json')) as {
      /** `null` leaves a component out of the sync. */
      componentSrcMap: Record<string, string | null>
    }
    expect(Object.keys(componentSrcMap).length).toBeGreaterThan(0)

    const stale = Object.entries(componentSrcMap).filter(
      ([name, file]) =>
        file !== null &&
        (!existsSync(resolve(process.cwd(), file)) || !new RegExp(`\\b${name}\\b`).test(read(file))),
    )

    expect(stale).toEqual([])
  })

  it('list every directory import, which the converter cannot resolve by itself', () => {
    const { compilerOptions } = JSON.parse(read('tsconfig.dssync.json')) as {
      compilerOptions: { paths: Record<string, string[]> }
    }
    const src = resolve(process.cwd(), 'src')
    const imported = readdirSync(src, { recursive: true, encoding: 'utf8' })
      .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file))
      .flatMap((file) => [...read(`src/${file}`).matchAll(/from ['"]@\/([^'"]+)['"]/g)])
      .map((match) => match[1]!)
    const directories = [...new Set(imported)].filter((path) => {
      const full = resolve(src, path)
      return existsSync(full) && statSync(full).isDirectory()
    })

    expect(directories.length).toBeGreaterThan(0)
    expect(directories.filter((path) => !(`@/${path}` in compilerOptions.paths))).toEqual([])
  })
})
