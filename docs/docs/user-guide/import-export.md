# Import & Export

Pantrie can export a household's inventory as **CSV** or **JSON**, and import
items from CSV, a Pantrie JSON export, or **Grocy**. Everything lives under
**Settings → Household Settings → Import & Export Inventory**.

## Who can do what

| Action                          | Viewer | Editor | Admin |
| ------------------------------- | :----: | :----: | :---: |
| Export (CSV / JSON)             |   ✅   |   ✅   |  ✅   |
| Import a file (preview/commit)  |        |   ✅   |  ✅   |
| Import live from a Grocy server |        |        |  ✅   |

Live Grocy import is admin-only because the Pantrie server makes requests to
the URL you type in, the same trust level as configuring the Mealie connection.

## Export formats

### JSON (full backup)

A versioned document that contains everything Pantrie stores about each item
and can be imported back without losing anything:

```json
{
  "format": "pantrie-inventory",
  "version": 1,
  "exported_at": "2026-11-29T18:00:00Z",
  "household": { "id": 1, "name": "Home" },
  "locations": [{ "name": "Fridge", "description": "Kitchen fridge", "icon": "🧊" }],
  "items": [
    {
      "name": "Milk",
      "quantity": "2.00",
      "unit": "L",
      "category": "Dairy",
      "location": "Fridge",
      "purchase_date": "2026-11-20",
      "expiration_date": "2026-12-01",
      "barcode": "0123456789012",
      "brand": "Acme",
      "description": null,
      "notes": null,
      "image_url": null,
      "ingredients": null,
      "nutritional_info": null
    }
  ]
}
```

* Categories and locations are referenced **by name**, never by database id,
  so a file exported from one Pantrie instance imports cleanly into another.
* `quantity` is a decimal string (two decimal places). Numbers are accepted on
  import too.
* `nutritional_info` is kept verbatim (it is a JSON string in Pantrie).
* The importer refuses files with a newer `version` than it understands. A
  bare JSON list of item objects is also accepted.

### CSV (spreadsheets)

One row per item with this header:

```text
name,quantity,unit,category,location,expiration_date,purchase_date,barcode,brand,description,notes,image_url,ingredients,nutritional_info
```

* Dates are `YYYY-MM-DD`.
* Cells that start with `=`, `+`, `-` or `@` are written with a leading
  apostrophe so spreadsheet apps don't run them as formulas. The importer
  removes that apostrophe again.
* Spreadsheet apps like to turn long barcodes into numbers like `1.23E+12`.
  Format the barcode column as text before saving.

## Importing

1. Pick a file (`.csv` or `.json`). The format is detected from the file name
   and content.
2. Choose what happens when a row matches an item you already have (see
   below).
3. Click **Preview import**. Nothing is saved yet. The preview lists every
   row with its action (**create**, **update**, **skip** or **error**), any
   errors (bad date, missing name, quantity that isn't a positive number with
   at most two decimals…), the new locations that would be created, and any
   unknown categories.
4. Click **Import N items** to apply it. All valid rows are written in a
   single transaction. Rows with errors are never imported, so you can fix
   them and import the file again.

### CSV columns on import

Only `name` is required. Header names are case-insensitive and these aliases
are accepted:

| Field             | Also accepted as                                                     |
| ----------------- | -------------------------------------------------------------------- |
| `name`            | `item`, `item name`, `product`, `product name`                       |
| `quantity`        | `qty`, `amount` (blank defaults to 1)                                |
| `unit`            | `uom`, `quantity unit`                                               |
| `category`        | `group`, `product group`                                             |
| `location`        | `storage`, `storage location`                                        |
| `expiration_date` | `expiration`, `expiry`, `expiry date`, `expires`, `best before`, `best before date` |
| `purchase_date`   | `purchase`, `purchased`, `purchased date`                            |
| `barcode`         | `upc`, `ean`, `gtin`                                                 |
| `notes`           | `note`                                                               |

Other columns are ignored, and the preview tells you which. Files must be
UTF-8. A byte-order mark from Excel is fine.

### Duplicate rule

A row **matches** an existing item in the household when all three are the
same:

1. **Identity**: the barcode if the row has one, otherwise the name
   (case-insensitive).
2. **Location**: case-insensitive name, or both unset.
3. **Expiration date**, or both unset.

Two cartons of milk with different expiration dates, or the same product in
the pantry and in the freezer, are separate items, just like in the rest of
Pantrie.

Each existing item can be matched by **at most one** row. So importing the
same file twice never creates duplicates, and two identical rows in one file
still turn into two items.

What happens on a match is up to you:

| Option                              | Behaviour                                                                                        |
| ----------------------------------- | ------------------------------------------------------------------------------------------------ |
| **Skip items that already exist** (default) | The existing item is left alone. Re-importing an export does nothing.                      |
| **Update existing items**           | The existing item gets the row's values. **Blank cells never erase data.** Only non-empty values are written. Rows that would change nothing are reported as skipped. |
| **Always add as new items**         | Matching is turned off and every valid row is created.                                          |

### Locations and categories

* **Locations** that don't exist yet in the household are **created**. The
  preview lists them. A JSON export's `locations` section also brings each
  location's description and icon.
* **Categories** are a shared, built-in list used by every household, so
  import only **maps** names onto existing categories (case-insensitive) and
  never creates new ones. Rows with an unknown category are imported without
  a category and flagged in the preview.

### Limits

| Setting                   | Default | Effect                                  |
| ------------------------- | ------- | --------------------------------------- |
| `IMPORT_MAX_UPLOAD_BYTES` | 5 MiB   | Larger uploads are rejected (HTTP 413). |
| `IMPORT_MAX_ROWS`         | 5000    | Files with more rows are rejected.      |

Both are environment variables on the backend.

## Migrating from Grocy

Pantrie maps Grocy's stock onto inventory items:

| Grocy                                       | Pantrie                                           |
| ------------------------------------------- | ------------------------------------------------- |
| Product name / description                  | Item name / description (HTML removed)            |
| Stock entry amount                          | Quantity (rounded to 2 decimals)                  |
| Product's stock quantity unit               | Unit                                              |
| Stock entry location, else product default  | Location (created if missing)                     |
| Product group                               | Category (only if a category with that name exists) |
| Best-before date (`2999-12-31` = never)     | Expiration date (none for "never")                |
| Purchased date                              | Purchase date (the earliest one when entries are merged) |
| First product barcode                       | Barcode                                           |
| Stock entry note                            | Notes                                             |

Stock entries for the same product, location, best-before date and unit are
added together into one Pantrie item. Entries with zero amount, or for unknown
products, are skipped and counted in the preview.

You can import from Grocy in two ways. Both give you the same preview and
duplicate handling as a file import.

### Option A: live from your Grocy server (admin)

Open **Import directly from Grocy**, enter the Grocy URL (for example
`https://grocy.example.com`) and an API key (Grocy → *Settings → Manage API
keys*), then preview. The Pantrie **server** must be able to reach that URL.
The key is used only for that request and is never stored.

### Option B: upload a Grocy bundle file

If the Pantrie server can't reach Grocy, build a bundle on any machine that
can, then upload it like any other file. A bundle is a JSON object holding the
raw API responses:

```bash
GROCY=https://grocy.example.com
KEY=your-api-key
get() { curl -fsS -H "GROCY-API-KEY: $KEY" "$GROCY/api/objects/$1"; }
cat > grocy-bundle.json <<EOF
{
  "products":         $(get products),
  "stock":            $(get stock),
  "locations":        $(get locations),
  "quantity_units":   $(get quantity_units),
  "product_groups":   $(get product_groups),
  "product_barcodes": $(get product_barcodes)
}
EOF
```

`product_groups` and `product_barcodes` are optional. The per-product summary
from `GET /api/stock` also works in place of `/api/objects/stock`, but it has
no per-entry locations or purchase dates.

## API

| Method & path                                              | Body / query                                                         |
| ---------------------------------------------------------- | -------------------------------------------------------------------- |
| `GET /api/v1/inventory/households/{id}/export`             | `?format=json` (default) or `csv`. Returns a file download.          |
| `POST /api/v1/inventory/households/{id}/import`            | multipart `file`; `?dry_run=true` (default) \| `false`, `?on_duplicate=skip\|update\|create`, optional `?format=csv\|json\|grocy` |
| `POST /api/v1/inventory/households/{id}/import/grocy`      | JSON `{ "base_url", "api_key", "dry_run": true, "on_duplicate": "skip" }` |

Both import endpoints return the same result:

```json
{
  "committed": false,
  "format": "csv",
  "on_duplicate": "skip",
  "summary": { "total": 3, "create": 1, "update": 0, "skip": 1, "error": 1 },
  "locations_to_create": ["Cellar"],
  "unknown_categories": [],
  "warnings": ["Ignored unknown column(s): colour"],
  "rows": [
    { "row": 1, "action": "create", "name": "Cheese", "location": "Cellar",
      "quantity": "1", "unit": "kg", "expiration_date": null,
      "matched_item_id": null, "errors": [], "warnings": [] },
    { "row": 2, "action": "skip", "name": "Milk", "matched_item_id": 12,
      "warnings": ["Matches existing item #12"], "errors": [] },
    { "row": 3, "action": "error", "name": "Bread",
      "errors": ["quantity: Input should be a valid decimal"], "warnings": [] }
  ]
}
```

`row` is the 1-based data row. In CSV the header doesn't count. A problem with
the whole file (not UTF-8, no `name` column, unsupported JSON version, too many
rows) returns HTTP 422 with an `error` message. A file that's too big returns
HTTP 413.
