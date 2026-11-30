import { apiClient } from './api'

// Inventory import/export (epic #3). See docs/docs/user-guide/import-export.md.

export type ExportFormat = 'csv' | 'json'
export type ImportFormat = 'csv' | 'json' | 'grocy'
export type DuplicateStrategy = 'skip' | 'update' | 'create'
export type RowAction = 'create' | 'update' | 'skip' | 'error'

export interface ImportRowResult {
  row: number
  action: RowAction
  name: string | null
  location: string | null
  quantity: string | null
  unit: string | null
  expiration_date: string | null
  matched_item_id: number | null
  errors: string[]
  warnings: string[]
}

export interface ImportSummary {
  total: number
  create: number
  update: number
  skip: number
  error: number
}

export interface ImportResult {
  committed: boolean
  format: ImportFormat
  on_duplicate: DuplicateStrategy
  summary: ImportSummary
  locations_to_create: string[]
  unknown_categories: string[]
  warnings: string[]
  rows: ImportRowResult[]
}

export interface ImportOptions {
  dryRun: boolean
  onDuplicate: DuplicateStrategy
}

/** Pull the server's filename out of a Content-Disposition header. */
const filenameFrom = (header: string | undefined, fallback: string): string => {
  const match = header?.match(/filename="?([^";]+)"?/i)
  return match?.[1] ?? fallback
}

/** Download the household's inventory; resolves with the saved filename. */
export const exportInventory = async (
  householdId: number,
  format: ExportFormat
): Promise<string> => {
  const response = await apiClient.get(`/inventory/households/${householdId}/export`, {
    params: { format },
    responseType: 'blob',
  })
  const filename = filenameFrom(
    response.headers['content-disposition'],
    `pantrie-inventory.${format}`
  )
  const url = URL.createObjectURL(response.data as Blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
  return filename
}

/** Preview (dryRun) or commit an import of a CSV / Pantrie JSON / Grocy bundle file. */
export const importInventoryFile = async (
  householdId: number,
  file: File,
  { dryRun, onDuplicate }: ImportOptions
): Promise<ImportResult> => {
  const body = new FormData()
  body.append('file', file)
  const response = await apiClient.post(`/inventory/households/${householdId}/import`, body, {
    params: { dry_run: dryRun, on_duplicate: onDuplicate },
    // Override the instance's JSON default (which would serialise the FormData
    // as JSON); axios then lets the browser add the multipart boundary.
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return response.data
}

/** Preview (dryRun) or commit an import fetched live from Grocy (household admin only). */
export const importFromGrocy = async (
  householdId: number,
  baseUrl: string,
  apiKey: string,
  { dryRun, onDuplicate }: ImportOptions
): Promise<ImportResult> => {
  const response = await apiClient.post(`/inventory/households/${householdId}/import/grocy`, {
    base_url: baseUrl,
    api_key: apiKey,
    dry_run: dryRun,
    on_duplicate: onDuplicate,
  })
  return response.data
}
