import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import InventoryImportExport from './InventoryImportExport'
import * as transfer from '@/services/inventoryTransfer'

vi.mock('@/services/inventoryTransfer', () => ({
  exportInventory: vi.fn(),
  importInventoryFile: vi.fn(),
  importFromGrocy: vi.fn(),
}))

const mockExport = vi.mocked(transfer.exportInventory)
const mockImportFile = vi.mocked(transfer.importInventoryFile)
const mockGrocy = vi.mocked(transfer.importFromGrocy)

const row = (over: Partial<transfer.ImportRowResult> = {}): transfer.ImportRowResult => ({
  row: 1,
  action: 'create',
  name: 'Milk',
  location: 'Fridge',
  quantity: '2.00',
  unit: 'L',
  expiration_date: '2026-12-01',
  matched_item_id: null,
  errors: [],
  warnings: [],
  ...over,
})

const result = (over: Partial<transfer.ImportResult> = {}): transfer.ImportResult => ({
  committed: false,
  format: 'csv',
  on_duplicate: 'skip',
  summary: { total: 3, create: 1, update: 0, skip: 1, error: 1 },
  locations_to_create: ['Cellar'],
  unknown_categories: ['Mystery'],
  warnings: ['Ignored unknown column(s): colour'],
  rows: [
    row(),
    row({ row: 2, action: 'skip', name: 'Rice', warnings: ['Matches existing item #4'] }),
    row({ row: 3, action: 'error', name: null, quantity: null, errors: ['name: Field required'] }),
  ],
  ...over,
})

const csvFile = () => new File(['name\nMilk\n'], 'inventory.csv', { type: 'text/csv' })

const pickFile = (file: File = csvFile()) =>
  fireEvent.change(screen.getByLabelText(/File \(CSV/), { target: { files: [file] } })

describe('InventoryImportExport', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  it('exports CSV and JSON', async () => {
    mockExport.mockResolvedValue('file')
    render(<InventoryImportExport householdId={7} canEdit={false} isAdmin={false} />)

    fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
    await waitFor(() => expect(mockExport).toHaveBeenCalledWith(7, 'csv'))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Export JSON' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }))
    await waitFor(() => expect(mockExport).toHaveBeenCalledWith(7, 'json'))
  })

  it('shows an export error', async () => {
    mockExport.mockRejectedValue({ response: { data: { error: 'nope' } } })
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)
    fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
    expect(await screen.findByText('nope')).toBeInTheDocument()
  })

  it('hides import for viewers', () => {
    render(<InventoryImportExport householdId={7} canEdit={false} isAdmin={false} />)
    expect(screen.getByText(/need editor or admin role to import/)).toBeInTheDocument()
    expect(screen.queryByLabelText(/File \(CSV/)).not.toBeInTheDocument()
    expect(screen.queryByText('Import directly from Grocy')).not.toBeInTheDocument()
  })

  it('previews a file, shows row errors and notes, then commits', async () => {
    mockImportFile
      .mockResolvedValueOnce(result())
      .mockResolvedValueOnce(result({ committed: true }))
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)

    const previewButton = screen.getByRole('button', { name: 'Preview import' })
    expect(previewButton).toBeDisabled()
    pickFile()
    fireEvent.change(screen.getByLabelText('When an item already exists'), {
      target: { value: 'update' },
    })
    fireEvent.click(previewButton)

    const preview = await screen.findByRole('region', { name: 'Import preview' })
    const file = mockImportFile.mock.calls[0][1]
    expect(mockImportFile).toHaveBeenCalledWith(7, file, { dryRun: true, onDuplicate: 'update' })
    expect(within(preview).getByTestId('import-summary')).toHaveTextContent(
      '1 to create0 to update1 to skip1 with errors'
    )
    expect(within(preview).getByText('name: Field required')).toBeInTheDocument()
    expect(within(preview).getByText('Matches existing item #4')).toBeInTheDocument()
    expect(within(preview).getByText(/New locations will be created: Cellar/)).toBeInTheDocument()
    expect(within(preview).getByText(/Unknown categories .*: Mystery/)).toBeInTheDocument()
    expect(within(preview).getByText('Ignored unknown column(s): colour')).toBeInTheDocument()
    expect(within(preview).getAllByText('2 L')).toHaveLength(2)

    fireEvent.click(within(preview).getByRole('button', { name: 'Import 1 item' }))
    expect(
      await screen.findByText(
        'Import complete: 1 added, 0 updated, 1 skipped, 1 with errors not imported.'
      )
    ).toBeInTheDocument()
    expect(mockImportFile).toHaveBeenLastCalledWith(7, file, {
      dryRun: false,
      onDuplicate: 'update',
    })
    expect(screen.queryByRole('region', { name: 'Import preview' })).not.toBeInTheDocument()
  })

  it('disables confirm when nothing would be imported, and cancel clears the preview', async () => {
    mockImportFile.mockResolvedValue(
      result({ summary: { total: 1, create: 0, update: 0, skip: 1, error: 0 }, rows: [row({ action: 'skip' })] })
    )
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)
    pickFile()
    fireEvent.click(screen.getByRole('button', { name: 'Preview import' }))

    expect(await screen.findByRole('button', { name: 'Import 0 items' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('region', { name: 'Import preview' })).not.toBeInTheDocument()
  })

  it('changing the file discards a stale preview', async () => {
    mockImportFile.mockResolvedValue(result())
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)
    pickFile()
    fireEvent.click(screen.getByRole('button', { name: 'Preview import' }))
    await screen.findByRole('region', { name: 'Import preview' })
    pickFile(new File(['x'], 'other.csv'))
    expect(screen.queryByRole('region', { name: 'Import preview' })).not.toBeInTheDocument()
  })

  it('shows file-level errors from the server', async () => {
    mockImportFile.mockRejectedValue({
      response: { data: { error: "CSV header must include a 'name' column" } },
    })
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)
    pickFile()
    fireEvent.click(screen.getByRole('button', { name: 'Preview import' }))
    expect(await screen.findByText("CSV header must include a 'name' column")).toBeInTheDocument()
  })

  it('reports a failed commit', async () => {
    mockImportFile.mockResolvedValueOnce(result()).mockRejectedValueOnce(new Error('down'))
    render(<InventoryImportExport householdId={7} canEdit isAdmin={false} />)
    pickFile()
    fireEvent.click(screen.getByRole('button', { name: 'Preview import' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Import 1 item' }))
    expect(await screen.findByText('Import failed; nothing was changed')).toBeInTheDocument()
  })

  it('lets admins preview and commit a live Grocy import', async () => {
    mockGrocy
      .mockResolvedValueOnce(result({ format: 'grocy' }))
      .mockResolvedValueOnce(result({ committed: true, summary: { total: 1, create: 1, update: 0, skip: 0, error: 0 } }))
    render(<InventoryImportExport householdId={7} canEdit isAdmin />)

    fireEvent.click(screen.getByText('Import directly from Grocy'))
    const previewGrocy = screen.getByRole('button', { name: 'Preview Grocy import' })
    expect(previewGrocy).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Grocy URL'), {
      target: { value: ' https://grocy.local ' },
    })
    fireEvent.change(screen.getByLabelText('Grocy API key'), { target: { value: 'secret' } })
    fireEvent.click(previewGrocy)

    await screen.findByRole('region', { name: 'Import preview' })
    expect(mockGrocy).toHaveBeenCalledWith(7, 'https://grocy.local', 'secret', {
      dryRun: true,
      onDuplicate: 'skip',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Import 1 item' }))
    expect(await screen.findByText('Import complete: 1 added, 0 updated, 0 skipped.')).toBeInTheDocument()
    expect(mockGrocy).toHaveBeenLastCalledWith(7, 'https://grocy.local', 'secret', {
      dryRun: false,
      onDuplicate: 'skip',
    })
  })
})
