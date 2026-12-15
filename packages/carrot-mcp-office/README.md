# carrot-mcp-office

Carrot MCP Office Server — Excel and Word automation via MCP.

## Features

- **Auto-backup**: All modifications are automatically versioned to `%APPDATA%/carrot-mcp/office/`
- **Legacy format support**: Automatically converts `.doc` → `.docx` and `.xls` → `.xlsx` via win32com (Windows)
- **Version history**: Track and restore file versions

## Tools

| Tool | Description |
|------|-------------|
| `version` | Get server version info and backup configuration |
| `convert_legacy` | Explicitly convert a legacy `.doc`/`.xls` file to `.docx`/`.xlsx` at a specified `output_path` |

### Excel Tools

| Tool | Description |
|------|-------------|
| `workbook_metadata` | Get workbook metadata (sheet names, properties) |
| `workbook_grep` | Search for exact substring in cell values across all sheets (or specific `sheet`). Case-insensitive by default, or regex. |
| `create_sheet` | Create a new sheet |
| `rename_sheet` | Rename a sheet |
| `delete_sheet` | Delete a sheet |
| `insert_rows` | Insert rows into a sheet |
| `delete_rows` | Delete rows from a sheet |
| `insert_columns` | Insert columns into a sheet |
| `delete_columns` | Delete columns from a sheet |
| `read_range` | Read cell values from a range as Markdown table (`format="markdown"`, default) or 2D array (`format="json"`) |
| `write_range` | Write a 2D array to a range (supports formulas) |
| `copy_range` | Copy a range to another location |
| `delete_range` | Clear cell contents in a range |
| `read_chart` | Read chart information from a sheet |
| `write_chart` | Create a chart (bar, line, pie, scatter) |
| `format_range` | Format cells (font, color, alignment, merge/unmerge) |

Read-only Excel tools accept `.xls`/`.xlsx` files (`.xls` auto-converted to internal cache on Windows). Write tools require `.xlsx` (use `convert_legacy` first for `.xls`).

### Word Tools

| Tool | Description |
|------|-------------|
| `inspect` | Inspect document structure (`total_paragraphs`, `table_count`, `image_count` including VML/OLE/table images, `ole_object_count`, `ole_objects` by ProgID, `math_count`, `textbox_count`, deduplicated `headers`/`footers`, `styles_used`). |
| `get_table` | Read table content as Markdown table (default) or 2D array (`format="json"`). Converts inline OMML formulas to LaTeX and supports `row_range` slicing. |
| `insert_para` | Insert paragraph(s) with multi-line (`\n`) or string list support |
| `modify_para` | Modify paragraph text |
| `format_para` | Format a paragraph (style, alignment, font) |
| `delete_para` | Delete a paragraph |
| `insert_table` | Insert a table with optional data |
| `modify_table` | Modify a table cell |
| `format_table` | Apply a table style |
| `delete_table` | Delete a table |
| `insert_image` | Insert an image |
| `delete_image` | Delete an inline image |
| `get_outline` | Get document outline as tree + flat list via OpenXML `w:outlineLvl` and bilingual heading recognition. Use flat array indices with `get_content`. |
| `get_content` | Get paragraphs (including embedded textboxes and OMML formulas as LaTeX), tables, and images (DrawingML, VML, and Visio/MathType OLE previews — EMF/WMF auto-rasterized to PNG on Windows, including inside tables, in visual order) by `heading`, `section`, or `paragraph`. Returns clean Markdown (`format="markdown"`, default) or structured metadata for precision editing (`format="json"`). |
| `grep` | Search for exact substring or regex across paragraphs, embedded textboxes, table cells, and headers/footers (including OMML formulas). Returns matches with heading path hierarchy, table header, and row data. |

Read-only Word tools accept `.doc`/`.docx` files (`.doc` auto-converted to internal cache on Windows). Write tools require `.docx` (use `convert_legacy` first for `.doc`).

### Backup Tools

| Tool | Description |
|------|-------------|
| `backup_history` | List all backup versions of a file |
| `backup_restore` | Restore a file to a specific backup version |

## Backup System

Backups are stored in `%APPDATA%/carrot-mcp/office/` with mirrored directory structure:

```
%APPDATA%/carrot-mcp/office/
├── _last_modified.txt
├── D/
│   └── docs/
│       └── reports/
│           ├── _versions.json
│           ├── file_v001.xlsx
│           ├── file_v002.xlsx
│           └── ...
```

- **Auto-versioning**: Every modification creates a new version
- **100 version limit**: Old versions are pruned when exceeded
- **14-day expiry**: Versions older than 14 days are automatically deleted
- **Version numbers**: Each mutation returns a `version` number in the result for LLM context

### Configuration

| Environment Variable | Default | Description |
|---------------------|---------|-------------|
| `CARROT_MCP_BACKUP_MAX_VERSIONS` | `100` | Max versions to keep per file |
| `CARROT_MCP_BACKUP_MAX_AGE_DAYS` | `14` | Days before auto-deletion |
| `CARROT_MCP_BACKUP_ROOT` | `%APPDATA%/carrot-mcp/office/` | Override backup root directory |

## Legacy Format Conversion

- **Read-only tools**: When passed a `.doc` or `.xls` path, the server converts it via an isolated win32com subprocess (120s timeout, lock-tolerant temp copy) into `%TEMP%/carrot-mcp-office/<hash>/` (or `/tmp/carrot-mcp-office/<hash>/`), without polluting the source directory. Subsequent reads reuse the cached copy while the source file is unchanged.
- **Write tools**: Legacy `.doc`/`.xls` cannot be edited in place and are explicitly rejected with guidance to call `convert_legacy(path, output_path)` first and then edit the converted `.docx`/`.xlsx`.

Requires `pywin32` on Windows. Returns error on other platforms.

## Usage

```bash
# Standalone
uv run carrot-mcp office

# Via main CLI
uv run carrot-mcp office
```
