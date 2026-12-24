/** The names the demo seeder guarantees. Coach marks key on these to highlight
 *  exactly one deterministic example row per anchor (single-example rule).
 *  Incidents are not among them: the demo warehouse injects one a day on its
 *  own calendar, so the anomaly step points at whichever opened last
 *  (`coachedIncident.ts`).
 *
 *  Kept in a zero-import module so product pages that only compare a row name
 *  do not pull the scenario model, chapters, or reducer into their chunks. */
export const SCENARIO_SEEDED = {
  editedEventName: 'Trial Started',
  editedFieldName: 'product_id',
  editedFieldValue: 'prod_monthly',
  editedFieldToken: '${product_id}',
  driftVariableName: 'product_id',
  branchName: 'feature/checkout-funnel',
  changedEventName: 'Buy Button Click',
  shadowCandidateName: 'app_heartbeat_v1',
  schemaDriftEventName: 'Purchase Completed',
  /** Its open enum violation (the warehouse sends GBP, which the plan's
   *  currency list lacks): the drift the step accepts. Filed by the first
   *  build's field-contract check over its newest hours (a replay skips that
   *  check, and the live collection waits for the history fill), so it is
   *  there when the demo opens. */
  schemaDriftFieldName: 'currency',
  schemaDriftType: 'enum_violation',
  firingRuleName: 'Spike & drift watch (demo)',
  /** An event the demo user does not watch yet (the seeder watches only a
   *  few purchase-side ones for them), so Watch is there to press. */
  foundEventName: 'Recipe Saved',
} as const
