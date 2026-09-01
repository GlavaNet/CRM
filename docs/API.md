# API

**Clients** — `GET/POST /api/clients`, `GET/DELETE /api/clients/<id>`,
`GET /api/clients/search`, `GET /api/clients/unlinked`,
`POST /api/clients/<id>/link`, `POST /api/clients/<id>/unlink`

**Quotes** — `GET/POST /api/quotes`, `GET/DELETE /api/quotes/<id>`,
`GET /api/quotes/<id>/revisions`, `POST /api/quotes/<id>/revisions/restore`

**Invoices** — `GET/POST /api/invoices`, `GET/DELETE /api/invoices/<id>`,
`POST /api/invoices/from-quote/<quote_id>`, `POST /api/invoices/<id>/status`,
`POST /api/invoices/<id>/payments`, `DELETE /api/invoices/<id>/payments/<payment_id>`,
`GET /api/invoices/<id>/revisions`, `POST /api/invoices/<id>/revisions/restore`

**Catalogs** — `GET/POST /api/catalogs`, `GET/DELETE /api/catalogs/<id>`,
`GET /api/catalogs/merged`, `POST /api/catalogs/<id>/activate` / `deactivate`,
`POST /api/catalogs/<id>/products`, `DELETE /api/catalogs/<id>/products/<sku>`,
`GET /api/catalogs/<id>/export`, `POST /api/catalogs/import`

**Vendor scrapers** — `GET /api/scrapers/vendors`, `GET /api/scrapers/vendors/<id>`,
`POST /api/scrapers/vendors/<id>/scrape`, `POST /api/scrapers/vendors/<id>/ingest`,
`POST /api/scrapers/scrape-all`

**Settings** — `GET/POST /api/settings`

**AI interview** — `GET /api/health`, `GET /api/models`, `POST /api/session/start`,
`POST /api/session/respond`, `POST /api/session/quote`,
`GET /api/session/transcript`, `GET /api/session/list`
