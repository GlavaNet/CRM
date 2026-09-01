# Database

Everything lives in one SQLite file, `data/crm.db`, built from
`schema.sql`. The main tables:

- `clients`, `contacts`
- `jobs` — links a quote to the invoice(s) that came from it
- `quotes`, `quote_bom_rows`, `quote_labor_rows`, `quote_revisions`
- `invoices`, `invoice_bom_rows`, `invoice_labor_rows`, `payments`, `invoice_revisions`
- `settings`

A quote or invoice's client is just a foreign key now, not a list stored
on the client record. Deleting a client unlinks their quotes/invoices
rather than deleting them — check `GET /api/clients/unlinked` if you want
to see what's not attached to anyone.

Catalogs are still flat JSON files under `data/catalogs/`, not in the
database.
