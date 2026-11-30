// What capture.mjs photographs. Each shot is a page (`url`), optionally an
// action on it (`prepare`), and optionally an element to crop to (`clip`).
// `ctx` is the freshly generated demo project: `ctx.projectUrl('events')`,
// `ctx.events['Recipe Saved'].id`, `ctx.branch`, `ctx.project.id`.
//
// A page that uses a shot names it as
//   ![What it shows](/img/screenshots/<id>.light.webp#gh-light-mode-only)
//   ![What it shows](/img/screenshots/<id>.dark.webp#gh-dark-mode-only)
// so the picture follows the reader's theme.

export const SHOTS = [
  {
    id: 'workspace',
    url: ctx => ctx.url('/o/default/workspace'),
  },
  {
    id: 'overview',
    url: ctx => ctx.projectUrl('overview'),
  },
  {
    id: 'events',
    url: ctx => ctx.projectUrl('events'),
  },
  {
    id: 'event-monitoring',
    url: ctx => ctx.projectUrl(`monitoring/event/${ctx.events['Recipe Saved'].id}`),
    // The hero, the volume chart, the open signal and Why it changed, cut
    // below the last of them.
    viewport: { height: 850 },
  },
  {
    id: 'anomalies',
    url: ctx => ctx.projectUrl('anomalies'),
  },
  {
    id: 'alerting-inbox',
    url: ctx => ctx.projectUrl('alerting'),
  },
  {
    id: 'reconciliation',
    url: ctx => ctx.projectUrl('reconciliation'),
  },
  {
    id: 'branches',
    url: ctx => ctx.projectUrl(`branches/${ctx.branch.id}`),
    prepare: async (page, h) => {
      // The Impact panel's wait has no spinner, so settle does not see it.
      await page.waitForFunction(
        () => !document.body.textContent?.includes("Working out what this branch's changes touch"),
        { timeout: 120_000 },
      )
      await h.settle()
    },
  },
  {
    id: 'docs-note',
    url: ctx => ctx.projectUrl('docs/project/guides/checkout-funnel.md'),
  },
  {
    id: 'data-sources',
    url: ctx => ctx.url('/settings/data-sources'),
  },
  {
    // The demo as it greets a newcomer: banner, welcome panel, chapters.
    id: 'demo-welcome',
    showDemo: true,
    url: ctx => ctx.projectUrl('overview'),
  },
  {
    id: 'command-palette',
    url: ctx => ctx.projectUrl('events'),
    prepare: async (page, h) => {
      await h.key('Control+k')
      await page.keyboard.type('purchase')
      // The search round trip can outlast the settle on a slow machine; the
      // dialog shows a "Searching…" group until the results arrive.
      await page.waitForFunction(
        () => !document.querySelector('[role="dialog"]')?.textContent?.includes('Searching…'),
        { timeout: 120_000 },
      )
      await h.settle()
    },
  },
  {
    id: 'event-edit',
    url: ctx => ctx.projectUrl(`events/screen-view/${ctx.events['Home Screen View'].id}/edit`),
  },
  {
    id: 'alert-rules',
    url: ctx => ctx.projectUrl('alerting'),
    prepare: (page, h) => h.click('Rules'),
  },
  {
    id: 'alert-rule-new',
    url: ctx => ctx.projectUrl('alerting'),
    prepare: async (page, h) => {
      await h.click('Rules')
      await h.click('Add rule')
      await page.keyboard.type('Checkout volume')
    },
  },
  {
    id: 'alert-destinations',
    url: ctx => ctx.projectUrl('alerting'),
    prepare: (page, h) => h.click('Destinations'),
  },
  {
    // A Slack destination's dialog, scrolled to its weekly digest switch.
    id: 'destination-edit',
    url: ctx => ctx.projectUrl('alerting'),
    prepare: async (page, h) => {
      await h.click('Destinations')
      await h.click('Edit destination Slack', { exact: false })
      await page.evaluate(() => {
        const label = [...document.querySelectorAll('[role="dialog"] label')].find(el =>
          el.textContent.includes('weekly digest'),
        )
        label?.scrollIntoView({ block: 'center' })
        // The dialog focuses its Name field; a focused, scrolled input reads as cut off.
        document.activeElement?.blur()
      })
      await h.settle()
    },
  },
  {
    id: 'branch-new',
    url: ctx => ctx.projectUrl('branches'),
    prepare: async (page, h) => {
      await h.click('New branch')
      await page.keyboard.type('checkout/paywall-copy')
    },
  },
  {
    id: 'scan-detail',
    url: ctx => ctx.projectUrl(`scans/${ctx.scan.id}`),
  },
  {
    id: 'scan-new',
    url: ctx => ctx.projectUrl('scans'),
    prepare: (page, h) => h.click('New scan'),
  },
  {
    id: 'metrics',
    url: ctx => ctx.projectUrl('metrics'),
  },
  {
    id: 'data-source-add',
    url: ctx => ctx.url('/settings/data-sources'),
    prepare: async (page, h) => {
      await h.click('Add connection')
      await page.keyboard.type('Production ClickHouse')
    },
  },
  {
    id: 'invitations',
    url: ctx => ctx.url('/settings/invitations'),
    prepare: async (page, h, ctx) => {
      await h.type('input[type="email"]', 'alex@acme.example')
      // Invite straight into the demo project, as an editor, with a note.
      await page.select('#invite-project', ctx.project.id)
      await h.settle()
      await page.select('#invite-project-role', 'editor')
      await h.type('#invite-note', 'We use this for the checkout events; start with Home.')
    },
  },
  {
    id: 'project-access',
    url: ctx => ctx.url('/settings/project/members'),
  },
  {
    id: 'api-key-create',
    url: ctx => ctx.url('/settings/api-keys'),
    prepare: async (page, h) => {
      await h.click('Create key')
      await page.keyboard.type('claude-agent')
    },
  },
  {
    id: 'docs-translate',
    url: ctx => ctx.projectUrl('docs/project/guides/checkout-funnel.md'),
    prepare: async (page, h) => {
      await h.click('Translate with AI')
      await page.keyboard.type('German')
    },
  },
]
