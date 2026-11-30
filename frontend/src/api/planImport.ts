import { api, withBranch } from './client'
import type { PlanCsvPreview } from '../types/planImport'

/**
 * `POST /projects/{slug}/plan/import-csv[/preview]`: the preview writes nothing
 * and lists what the import would create, update or skip with every row error;
 * the apply writes the whole file or nothing. Both take the file's text.
 */
export const planImportApi = {
  preview: (slug: string, csv: string, branchId?: string | null) =>
    api.post<PlanCsvPreview>(withBranch(`/projects/${slug}/plan/import-csv/preview`, branchId), {
      csv,
    }),
  apply: (slug: string, csv: string, branchId?: string | null) =>
    api.post<PlanCsvPreview>(withBranch(`/projects/${slug}/plan/import-csv`, branchId), { csv }),
}
