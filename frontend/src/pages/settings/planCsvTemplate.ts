/** The columns the tracking plan CSV import reads, in the template's order. */
export const PLAN_CSV_COLUMNS = [
  'event',
  'event_type',
  'description',
  'owner',
  'property',
  'property_type',
  'required',
] as const

/**
 * A template to fill in: one row per event, or per property of an event, with
 * the event's columns repeated on each of its property rows.
 */
export function planCsvTemplate(): string {
  const rows = [
    PLAN_CSV_COLUMNS.join(','),
    'signup_completed,Screen,The account was created,,plan_id,string,true',
    'signup_completed,Screen,,,referrer,string,false',
    'checkout_started,Action,The checkout page was opened,,,,',
  ]
  return rows.join('\n') + '\n'
}

export const PLAN_CSV_TEMPLATE_FILENAME = 'tripl-tracking-plan-template.csv'
