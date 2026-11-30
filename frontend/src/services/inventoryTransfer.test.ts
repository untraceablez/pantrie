import { describe, it, expect, beforeEach, vi } from 'vitest'
import { exportInventory, importFromGrocy, importInventoryFile } from './inventoryTransfer'

const mockApi = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/services/api', () => ({ apiClient: mockApi }))

describe('inventoryTransfer service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('downloads an export using the server-provided filename', async () => {
    const blob = new Blob(['name\n'], { type: 'text/csv' })
    mockApi.get.mockResolvedValue({
      data: blob,
      headers: { 'content-disposition': 'attachment; filename="pantrie-inventory-home.csv"' },
    })
    const createUrl = vi.fn(() => 'blob:x')
    const revokeUrl = vi.fn()
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: revokeUrl })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    expect(await exportInventory(3, 'csv')).toBe('pantrie-inventory-home.csv')
    expect(mockApi.get).toHaveBeenCalledWith('/inventory/households/3/export', {
      params: { format: 'csv' },
      responseType: 'blob',
    })
    expect(createUrl).toHaveBeenCalledWith(blob)
    expect(click).toHaveBeenCalledOnce()
    expect(revokeUrl).toHaveBeenCalledWith('blob:x')
    expect(document.querySelector('a[download]')).toBeNull() // link cleaned up
  })

  it('falls back to a default filename', async () => {
    mockApi.get.mockResolvedValue({ data: new Blob(['{}']), headers: {} })
    Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:y'), revokeObjectURL: vi.fn() })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    expect(await exportInventory(3, 'json')).toBe('pantrie-inventory.json')
  })

  it('uploads a file as multipart with dry-run and duplicate options', async () => {
    mockApi.post.mockResolvedValue({ data: { committed: false } })
    const file = new File(['name\nMilk\n'], 'inv.csv')
    expect(await importInventoryFile(3, file, { dryRun: true, onDuplicate: 'update' })).toEqual({
      committed: false,
    })
    const [url, body, config] = mockApi.post.mock.calls[0]
    expect(url).toBe('/inventory/households/3/import')
    expect((body as FormData).get('file')).toBe(file)
    expect(config).toEqual({
      params: { dry_run: true, on_duplicate: 'update' },
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  })

  it('posts Grocy credentials for a live import', async () => {
    mockApi.post.mockResolvedValue({ data: { committed: true } })
    await importFromGrocy(3, 'https://g', 'k', { dryRun: false, onDuplicate: 'skip' })
    expect(mockApi.post).toHaveBeenCalledWith('/inventory/households/3/import/grocy', {
      base_url: 'https://g',
      api_key: 'k',
      dry_run: false,
      on_duplicate: 'skip',
    })
  })
})
