import { describe, expect, it } from 'vitest'

import {
  DEFAULT_ITEMS_TEMPLATES,
  DEFAULT_MESSAGE_TEMPLATES,
  TEMPLATE_VARIABLE_OPTIONS,
} from './constants'
import { renderTemplatePreview } from './templatePreview'

describe('renderTemplatePreview', () => {
  it('fills every variable of the default message templates', () => {
    for (const template of Object.values(DEFAULT_MESSAGE_TEMPLATES)) {
      expect(renderTemplatePreview(template)).not.toContain('${')
    }
  })

  it('leads the default item with its plain-English sentence', () => {
    const [sentence, numbers] = renderTemplatePreview(DEFAULT_ITEMS_TEMPLATES.plain).split('\n')
    expect(sentence).toBe(
      '- checkout_started arrived 42% less often than usual between 09:00 and 10:00 (owner: Ann).',
    )
    expect(numbers).toMatch(/^ {2}Event checkout_started: down, actual=580/)
  })

  it('fills every message variable the editor offers', () => {
    for (const { name } of TEMPLATE_VARIABLE_OPTIONS) {
      expect(renderTemplatePreview(`\${${name}}`)).not.toBe(`\${${name}}`)
    }
  })

  it('previews the default as the reader sees it: project first, footer last', () => {
    const lines = renderTemplatePreview(DEFAULT_MESSAGE_TEMPLATES.plain).split('\n')

    expect(lines[0]).toBe('[tripl · Demo shop] 2 alerts')
    expect(lines.at(-1)).toMatch(/^tripl checks this project's tracking plan/)
  })
})
