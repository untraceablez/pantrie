import { useRef, useState } from 'react'
import {
  exportInventory,
  importFromGrocy,
  importInventoryFile,
  type DuplicateStrategy,
  type ExportFormat,
  type ImportOptions,
  type ImportResult,
  type RowAction,
} from '@/services/inventoryTransfer'

interface InventoryImportExportProps {
  householdId: number
  canEdit: boolean
  isAdmin: boolean
}

type ImportSource =
  | { kind: 'file'; file: File }
  | { kind: 'grocy'; baseUrl: string; apiKey: string }

const ACTION_STYLES: Record<RowAction, string> = {
  create: 'bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300',
  update: 'bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300',
  skip: 'bg-gray-100 text-gray-700 dark:bg-gray-700 dark:text-gray-300',
  error: 'bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300',
}

const DUPLICATE_LABELS: Record<DuplicateStrategy, string> = {
  skip: 'Skip items that already exist',
  update: 'Update existing items',
  create: 'Always add as new items',
}

const inputClass =
  'block w-full rounded-md border-gray-300 dark:border-gray-600 dark:bg-gray-700 dark:text-white shadow-sm focus:border-primary focus:ring-primary sm:text-sm'
const primaryButton =
  'px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed'
const secondaryButton =
  'px-4 py-2 border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-200 rounded-md hover:bg-gray-50 dark:hover:bg-gray-700 disabled:opacity-50 disabled:cursor-not-allowed'

const errorMessage = (err: unknown, fallback: string): string =>
  (err as { response?: { data?: { error?: string } } } | null)?.response?.data?.error || fallback

export default function InventoryImportExport({
  householdId,
  canEdit,
  isAdmin,
}: Readonly<InventoryImportExportProps>) {
  const fileInput = useRef<HTMLInputElement>(null)
  const [exporting, setExporting] = useState<ExportFormat | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const [onDuplicate, setOnDuplicate] = useState<DuplicateStrategy>('skip')
  const [grocyUrl, setGrocyUrl] = useState('')
  const [grocyKey, setGrocyKey] = useState('')
  const [source, setSource] = useState<ImportSource | null>(null)
  const [preview, setPreview] = useState<ImportResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')

  const clearPreview = () => {
    setPreview(null)
    setSource(null)
  }

  const runImport = (src: ImportSource, options: ImportOptions) =>
    src.kind === 'file'
      ? importInventoryFile(householdId, src.file, options)
      : importFromGrocy(householdId, src.baseUrl, src.apiKey, options)

  const handleExport = async (format: ExportFormat) => {
    setError('')
    setExporting(format)
    try {
      await exportInventory(householdId, format)
    } catch (err) {
      console.error('Error exporting inventory:', err)
      setError(errorMessage(err, 'Failed to export inventory'))
    } finally {
      setExporting(null)
    }
  }

  const handlePreview = async (src: ImportSource) => {
    setError('')
    setSuccess('')
    setBusy(true)
    try {
      setPreview(await runImport(src, { dryRun: true, onDuplicate }))
      setSource(src)
    } catch (err) {
      console.error('Error previewing import:', err)
      clearPreview()
      setError(errorMessage(err, 'Failed to read the import file'))
    } finally {
      setBusy(false)
    }
  }

  const handleConfirm = async () => {
    if (!source) return
    setError('')
    setBusy(true)
    try {
      const result = await runImport(source, { dryRun: false, onDuplicate })
      const { create, update, skip, error: failed } = result.summary
      setSuccess(
        `Import complete: ${create} added, ${update} updated, ${skip} skipped` +
          (failed ? `, ${failed} with errors not imported` : '') +
          '.'
      )
      clearPreview()
      setFile(null)
      if (fileInput.current) fileInput.current.value = ''
    } catch (err) {
      console.error('Error importing inventory:', err)
      setError(errorMessage(err, 'Import failed; nothing was changed'))
    } finally {
      setBusy(false)
    }
  }

  const applicable = preview ? preview.summary.create + preview.summary.update : 0

  return (
    <div className="bg-white dark:bg-gray-800 rounded-lg shadow-sm p-6">
      <div className="mb-4">
        <h2 className="text-xl font-semibold text-gray-900 dark:text-white">
          Import &amp; Export Inventory
        </h2>
        <p className="text-sm text-gray-600 dark:text-gray-400 mt-1">
          Download a backup of this household's inventory, or bring items in from a spreadsheet,
          another Pantrie, or Grocy.
        </p>
      </div>

      {error && (
        <div className="mb-4 p-3 bg-red-50 dark:bg-red-900/30 border border-red-200 dark:border-red-700 rounded-md">
          <p className="text-sm text-red-800 dark:text-red-200">{error}</p>
        </div>
      )}
      {success && (
        <div className="mb-4 p-3 bg-green-50 dark:bg-green-900/30 border border-green-200 dark:border-green-700 rounded-md">
          <p className="text-sm text-green-800 dark:text-green-200">{success}</p>
        </div>
      )}

      {/* Export */}
      <div className="mb-6">
        <h3 className="text-sm font-medium text-gray-700 dark:text-gray-200 mb-2">Export</h3>
        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            onClick={() => handleExport('csv')}
            disabled={exporting !== null}
            className={secondaryButton}
          >
            {exporting === 'csv' ? 'Exporting...' : 'Export CSV'}
          </button>
          <button
            type="button"
            onClick={() => handleExport('json')}
            disabled={exporting !== null}
            className={secondaryButton}
          >
            {exporting === 'json' ? 'Exporting...' : 'Export JSON'}
          </button>
        </div>
        <p className="text-xs text-gray-500 dark:text-gray-400 mt-2">
          CSV opens in any spreadsheet. JSON is a complete backup that can be imported back.
        </p>
      </div>

      {/* Import */}
      <div className="border-t border-gray-200 dark:border-gray-700 pt-6">
        <h3 className="text-sm font-medium text-gray-700 dark:text-gray-200 mb-2">Import</h3>
        {canEdit ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label
                  htmlFor="import-file"
                  className="block text-sm text-gray-700 dark:text-gray-200 mb-1"
                >
                  File (CSV, Pantrie JSON or Grocy bundle)
                </label>
                <input
                  ref={fileInput}
                  id="import-file"
                  type="file"
                  accept=".csv,.json,text/csv,application/json"
                  onChange={(e) => {
                    setFile(e.target.files?.[0] ?? null)
                    clearPreview()
                  }}
                  disabled={busy}
                  className="block w-full text-sm text-gray-700 dark:text-gray-200"
                />
              </div>
              <div>
                <label
                  htmlFor="import-duplicates"
                  className="block text-sm text-gray-700 dark:text-gray-200 mb-1"
                >
                  When an item already exists
                </label>
                <select
                  id="import-duplicates"
                  value={onDuplicate}
                  onChange={(e) => {
                    setOnDuplicate(e.target.value as DuplicateStrategy)
                    clearPreview()
                  }}
                  disabled={busy}
                  className={inputClass}
                >
                  {(Object.keys(DUPLICATE_LABELS) as DuplicateStrategy[]).map((key) => (
                    <option key={key} value={key}>
                      {DUPLICATE_LABELS[key]}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <button
              type="button"
              onClick={() => file && handlePreview({ kind: 'file', file })}
              disabled={!file || busy}
              className={primaryButton}
            >
              {busy && !preview ? 'Checking...' : 'Preview import'}
            </button>

            {isAdmin && (
              <details className="rounded-md border border-gray-200 dark:border-gray-700 p-4">
                <summary className="cursor-pointer text-sm font-medium text-gray-700 dark:text-gray-200">
                  Import directly from Grocy
                </summary>
                <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div>
                    <label
                      htmlFor="grocy-url"
                      className="block text-sm text-gray-700 dark:text-gray-200 mb-1"
                    >
                      Grocy URL
                    </label>
                    <input
                      id="grocy-url"
                      type="url"
                      value={grocyUrl}
                      onChange={(e) => {
                        setGrocyUrl(e.target.value)
                        clearPreview()
                      }}
                      placeholder="https://grocy.example.com"
                      className={inputClass}
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="grocy-key"
                      className="block text-sm text-gray-700 dark:text-gray-200 mb-1"
                    >
                      Grocy API key
                    </label>
                    <input
                      id="grocy-key"
                      type="password"
                      autoComplete="off"
                      value={grocyKey}
                      onChange={(e) => {
                        setGrocyKey(e.target.value)
                        clearPreview()
                      }}
                      className={inputClass}
                    />
                  </div>
                </div>
                <p className="text-xs text-gray-500 dark:text-gray-400 mt-2">
                  The key is used for this import only and is not stored.
                </p>
                <button
                  type="button"
                  onClick={() =>
                    handlePreview({
                      kind: 'grocy',
                      baseUrl: grocyUrl.trim(),
                      apiKey: grocyKey.trim(),
                    })
                  }
                  disabled={!grocyUrl.trim() || !grocyKey.trim() || busy}
                  className={`mt-3 ${primaryButton}`}
                >
                  Preview Grocy import
                </button>
              </details>
            )}
          </div>
        ) : (
          <div className="p-3 bg-yellow-50 dark:bg-yellow-900/30 border border-yellow-200 dark:border-yellow-700 rounded-md">
            <p className="text-sm text-yellow-800 dark:text-yellow-200">
              You need editor or admin role to import items.
            </p>
          </div>
        )}
      </div>

      {preview && (
        <ImportPreview
          preview={preview}
          busy={busy}
          applicable={applicable}
          onConfirm={handleConfirm}
          onCancel={clearPreview}
        />
      )}
    </div>
  )
}

interface ImportPreviewProps {
  preview: ImportResult
  busy: boolean
  applicable: number
  onConfirm: () => void
  onCancel: () => void
}

function ImportPreview({
  preview,
  busy,
  applicable,
  onConfirm,
  onCancel,
}: Readonly<ImportPreviewProps>) {
  const { summary } = preview
  const notes = [
    ...preview.warnings,
    ...(preview.locations_to_create.length
      ? [`New locations will be created: ${preview.locations_to_create.join(', ')}`]
      : []),
    ...(preview.unknown_categories.length
      ? [
          `Unknown categories (items will have no category): ${preview.unknown_categories.join(', ')}`,
        ]
      : []),
  ]

  return (
    <section aria-label="Import preview" className="mt-6 border-t border-gray-200 dark:border-gray-700 pt-6">
      <h3 className="text-sm font-medium text-gray-700 dark:text-gray-200 mb-3">Preview</h3>
      <div className="flex flex-wrap gap-2 mb-3 text-sm" data-testid="import-summary">
        {(['create', 'update', 'skip', 'error'] as const).map((action) => (
          <span key={action} className={`px-2 py-1 rounded ${ACTION_STYLES[action]}`}>
            {summary[action]} {action === 'error' ? 'with errors' : `to ${action}`}
          </span>
        ))}
      </div>

      {notes.length > 0 && (
        <ul className="mb-3 list-disc list-inside text-sm text-yellow-800 dark:text-yellow-200">
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}

      <div className="max-h-96 overflow-auto border border-gray-200 dark:border-gray-700 rounded-md">
        <table className="min-w-full text-sm">
          <thead className="bg-gray-50 dark:bg-gray-700 text-left text-gray-600 dark:text-gray-300 sticky top-0">
            <tr>
              <th className="px-3 py-2">Row</th>
              <th className="px-3 py-2">Action</th>
              <th className="px-3 py-2">Item</th>
              <th className="px-3 py-2">Quantity</th>
              <th className="px-3 py-2">Location</th>
              <th className="px-3 py-2">Expires</th>
              <th className="px-3 py-2">Notes</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-200 dark:divide-gray-700 text-gray-900 dark:text-gray-100">
            {preview.rows.map((row) => (
              <tr key={row.row}>
                <td className="px-3 py-2 text-gray-500">{row.row}</td>
                <td className="px-3 py-2">
                  <span className={`px-2 py-0.5 rounded text-xs ${ACTION_STYLES[row.action]}`}>
                    {row.action}
                  </span>
                </td>
                <td className="px-3 py-2">{row.name ?? '—'}</td>
                <td className="px-3 py-2">
                  {row.quantity ? `${Number(row.quantity)} ${row.unit ?? ''}`.trim() : ''}
                </td>
                <td className="px-3 py-2">{row.location ?? ''}</td>
                <td className="px-3 py-2">{row.expiration_date ?? ''}</td>
                <td className="px-3 py-2">
                  {row.errors.map((msg) => (
                    <p key={msg} className="text-red-700 dark:text-red-300">
                      {msg}
                    </p>
                  ))}
                  {row.warnings.map((msg) => (
                    <p key={msg} className="text-gray-500 dark:text-gray-400">
                      {msg}
                    </p>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="flex justify-end gap-3 mt-4">
        <button type="button" onClick={onCancel} disabled={busy} className={secondaryButton}>
          Cancel
        </button>
        <button
          type="button"
          onClick={onConfirm}
          disabled={busy || applicable === 0}
          className={primaryButton}
        >
          {busy ? 'Importing...' : `Import ${applicable} item${applicable === 1 ? '' : 's'}`}
        </button>
      </div>
    </section>
  )
}
