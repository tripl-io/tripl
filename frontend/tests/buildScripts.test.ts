import { execFileSync, spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

const LAZY_CHUNKS = ['sql-editor', 'sql-format', 'charts-vendor', 'DocsPage', 'DocEditor']

let dir: string

beforeEach(() => {
  dir = mkdtempSync(path.join(tmpdir(), 'tripl-scripts-'))
})

afterEach(() => {
  rmSync(dir, { recursive: true, force: true })
})

function checkBudget(
  chunks: string[],
  {
    cssBytes = 0,
    meta = { chunks: { 'index-Ab1_-x9Z.js': ['src/main.tsx'] } },
  }: {
    cssBytes?: number
    meta?: { chunks: Record<string, string[]> } | null
  } = {},
) {
  const distDir = path.join(dir, 'dist')
  mkdirSync(path.join(distDir, 'assets'), { recursive: true })
  writeFileSync(
    path.join(distDir, 'index.html'),
    [
      '<link rel="stylesheet" href="/assets/index-Ab1_-x9Z.css">',
      '<script type="module" src="/assets/index-Ab1_-x9Z.js"></script>',
    ].join('\n'),
  )
  writeFileSync(path.join(distDir, 'assets', 'index-Ab1_-x9Z.css'), Buffer.alloc(cssBytes))
  for (const name of ['index', ...chunks]) {
    writeFileSync(path.join(distDir, 'assets', `${name}-Ab1_-x9Z.js`), '')
  }
  const metaPath = path.join(dir, '.bundle-meta.json')
  if (meta !== null) writeFileSync(metaPath, JSON.stringify(meta))
  return spawnSync('node', ['scripts/check-bundle-budget.mjs', distDir, metaPath], {
    encoding: 'utf8',
  })
}

describe('bundle budget', () => {
  it('passes when every on-demand chunk was built and stayed off the first load', () => {
    expect(checkBudget(LAZY_CHUNKS).status).toBe(0)
  })

  it.each(LAZY_CHUNKS)('fails when the build has no %s chunk', (missing) => {
    const result = checkBudget(LAZY_CHUNKS.filter((name) => name !== missing))

    expect(result.status).toBe(1)
    expect(result.stderr).toContain(`no ${missing} chunk`)
  })

  it('does not take the lazy wrapper chunk for the editor itself', () => {
    const result = checkBudget([
      ...LAZY_CHUNKS.filter((name) => name !== 'sql-editor'),
      'sql-editor-lazy',
    ])

    expect(result.status).toBe(1)
    expect(result.stderr).toContain('no sql-editor chunk')
  })

  it('fails when critical-path CSS exceeds its budget', () => {
    const result = checkBudget(LAZY_CHUNKS, { cssBytes: 200_001 })

    expect(result.status).toBe(1)
    expect(result.stderr).toContain('critical path CSS')
  })

  it('fails when a forbidden package lands on the critical path', () => {
    const result = checkBudget(LAZY_CHUNKS, {
      meta: {
        chunks: {
          'index-Ab1_-x9Z.js': ['src/main.tsx', 'node_modules/recharts/es6/index.js'],
        },
      },
    })

    expect(result.status).toBe(1)
    expect(result.stderr).toContain('node_modules/recharts/')
  })

  it('fails when bundle metadata is missing', () => {
    const result = checkBudget(LAZY_CHUNKS, { meta: null })

    expect(result.status).toBe(1)
    expect(result.stderr).toContain('missing bundle metadata')
  })
})

describe('third-party licenses', () => {
  it('include every package whose CSS the app stylesheet imports', () => {
    execFileSync('node', ['scripts/third-party-licenses.mjs', dir], { encoding: 'utf8' })

    const index = JSON.parse(readFileSync(path.join(dir, 'frontend', 'index.json'), 'utf8')) as {
      name: string
      files: string[]
    }[]
    for (const name of ['tailwindcss', 'tw-animate-css']) {
      expect(index.find((entry) => entry.name === name)?.files.length).toBeGreaterThan(0)
    }
  })
})
