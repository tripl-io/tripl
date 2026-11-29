// Importing a tracking plan from a CSV file, aliased from the committed backend
// OpenAPI (`api.gen.ts`): the request and the preview both routes answer with.
import type { components } from './api.gen'

type Schemas = components['schemas']

export type PlanCsvPreview = Schemas['PlanCsvPreview']
export type PlanCsvChange = Schemas['PlanCsvChange']
export type PlanCsvRowError = Schemas['PlanCsvRowError']
