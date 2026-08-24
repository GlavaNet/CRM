"""
catalog.py
──────────
Catalog management module for the quote builder.

Each catalog is a self-contained JSON file in the catalogs/ directory.
All products across active catalogs are merged for the quote builder BOM browser,
with each product tagged with its source catalog_id and catalog_name.

Catalog file schema:
{
    "catalog_id":   "ubiquiti",          # filesystem-safe slug, matches filename
    "name":         "Ubiquiti UniFi",    # display name
    "vendor":       "Ubiquiti Networks", # vendor / manufacturer
    "active":       true,                # included in merged output when true
    "version":      "2025-08",           # freeform version / date string
    "description":  "...",              # optional
    "products": [
        {
            "sku":   "U7-Pro",
            "name":  "UniFi AP U7 Pro",
            "cat":   "Access Points",    # category within this catalog
            "price": 189,               # base cost / MSRP
            "desc":  "...",             # short tagline
            "specs": { "Section": { "Key": "Value" } },   # optional
            "notes": "..."              # optional installer notes
        }
    ]
}

Route handlers registered here expect a Flask `app` passed in from server.py.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from flask import jsonify, request


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _catalog_id_from_name(name: str) -> str:
    slug = name.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug.strip("-") or "catalog"

def _catalog_path(catalogs_dir: Path, catalog_id: str) -> Path:
    safe = "".join(c for c in catalog_id if c.isalnum() or c in "-_")
    return catalogs_dir / f"{safe}.json"

def _load_catalog(catalogs_dir: Path, catalog_id: str) -> dict | None:
    p = _catalog_path(catalogs_dir, catalog_id)
    if not p.exists():
        return None
    return json.loads(p.read_text())

def _save_catalog(catalogs_dir: Path, data: dict) -> None:
    _catalog_path(catalogs_dir, data["catalog_id"]).write_text(
        json.dumps(data, indent=2)
    )

def _validate_product(p: dict) -> list[str]:
    """Return list of validation error strings, empty if valid."""
    errors = []
    if not (p.get("sku") or "").strip():
        errors.append("sku is required")
    if not (p.get("name") or "").strip():
        errors.append("name is required")
    if not isinstance(p.get("price"), (int, float)):
        errors.append("price must be a number")
    return errors


# ── Route registration ─────────────────────────────────────────────────────────

def register_catalog_routes(app, catalogs_dir: Path) -> None:
    """
    Register all /api/catalogs/* routes on the provided Flask app.
    Called from server.py during startup.
    """

    @app.route("/api/catalogs", methods=["GET"])
    def list_catalogs():
        """
        Return a summary of all catalogs (never includes full product lists).
        Optional ?active=true to filter to active-only.
        """
        active_only = request.args.get("active", "").lower() == "true"
        catalogs = []
        for f in sorted(catalogs_dir.glob("*.json"), key=lambda p: p.name):
            try:
                data = json.loads(f.read_text())
                if active_only and not data.get("active", True):
                    continue
                catalogs.append({
                    "catalog_id":    data.get("catalog_id", f.stem),
                    "name":          data.get("name", f.stem),
                    "vendor":        data.get("vendor", ""),
                    "active":        data.get("active", True),
                    "version":       data.get("version", ""),
                    "description":   data.get("description", ""),
                    "product_count": len(data.get("products", [])),
                    "updated_at":    data.get("updated_at", ""),
                })
            except Exception:
                continue
        return jsonify({"catalogs": catalogs})


    @app.route("/api/catalogs/merged", methods=["GET"])
    def get_merged_catalog():
        """
        Return all products from all active catalogs merged into a single list.
        Each product is tagged with catalog_id and catalog_name.
        This is what the quote builder BOM browser fetches on load.
        """
        merged = []
        for f in sorted(catalogs_dir.glob("*.json"), key=lambda p: p.name):
            try:
                data = json.loads(f.read_text())
                if not data.get("active", True):
                    continue
                cid   = data.get("catalog_id", f.stem)
                cname = data.get("name", cid)
                for product in data.get("products", []):
                    merged.append({
                        **product,
                        "catalog_id":   cid,
                        "catalog_name": cname,
                    })
            except Exception:
                continue
        return jsonify({"products": merged, "count": len(merged)})


    @app.route("/api/catalogs/<catalog_id>", methods=["GET"])
    def get_catalog(catalog_id):
        """Return a full catalog including all products."""
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404
        return jsonify(data)


    @app.route("/api/catalogs", methods=["POST"])
    def save_catalog():
        """
        Create or update a catalog.
        If catalog_id is provided and exists, replaces it in full.
        If catalog_id is absent, generates one from the name.

        Body: full catalog object (schema above).
        Products array is optional — if omitted, existing products are preserved.
        """
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "name is required"}), 400

        catalog_id = (data.get("catalog_id") or "").strip()
        if not catalog_id:
            catalog_id = _catalog_id_from_name(name)
            counter    = 2
            while _catalog_path(catalogs_dir, catalog_id).exists():
                existing = _load_catalog(catalogs_dir, catalog_id)
                if existing and existing.get("name") == name:
                    break
                catalog_id = f"{_catalog_id_from_name(name)}-{counter}"
                counter += 1

        existing = _load_catalog(catalogs_dir, catalog_id)

        catalog = {
            "catalog_id":  catalog_id,
            "name":        name,
            "vendor":      data.get("vendor", ""),
            "active":      data.get("active", True),
            "version":     data.get("version", ""),
            "description": data.get("description", ""),
            "products":    data.get("products", existing.get("products", []) if existing else []),
            "created_at":  existing.get("created_at", _now_iso()) if existing else _now_iso(),
            "updated_at":  _now_iso(),
        }

        _save_catalog(catalogs_dir, catalog)
        return jsonify({
            "status":        "saved",
            "catalog_id":    catalog_id,
            "product_count": len(catalog["products"]),
            "created":       not bool(existing),
        })


    @app.route("/api/catalogs/<catalog_id>", methods=["DELETE"])
    def delete_catalog(catalog_id):
        """Permanently delete a catalog file."""
        p = _catalog_path(catalogs_dir, catalog_id)
        if not p.exists():
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404
        p.unlink()
        return jsonify({"status": "deleted", "catalog_id": catalog_id})


    @app.route("/api/catalogs/<catalog_id>/activate", methods=["POST"])
    def activate_catalog(catalog_id):
        """Mark a catalog as active — its products appear in the BOM browser."""
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404
        data["active"]     = True
        data["updated_at"] = _now_iso()
        _save_catalog(catalogs_dir, data)
        return jsonify({"status": "activated", "catalog_id": catalog_id})


    @app.route("/api/catalogs/<catalog_id>/deactivate", methods=["POST"])
    def deactivate_catalog(catalog_id):
        """Mark a catalog as inactive — hidden from the BOM browser."""
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404
        data["active"]     = False
        data["updated_at"] = _now_iso()
        _save_catalog(catalogs_dir, data)
        return jsonify({"status": "deactivated", "catalog_id": catalog_id})


    @app.route("/api/catalogs/<catalog_id>/products", methods=["POST"])
    def save_product(catalog_id):
        """
        Add or update a single product within a catalog.
        Matches on SKU — updates if found, appends if new.

        Body: single product object (sku, name, cat, price required).
        """
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404

        product = request.get_json(silent=True)
        if not product:
            return jsonify({"error": "no product data provided"}), 400

        errors = _validate_product(product)
        if errors:
            return jsonify({"error": "; ".join(errors)}), 400

        sku      = product["sku"].strip()
        products = data.get("products", [])
        idx      = next((i for i, p in enumerate(products) if p.get("sku") == sku), None)
        created  = idx is None

        if idx is not None:
            products[idx] = product
        else:
            products.append(product)

        data["products"]   = products
        data["updated_at"] = _now_iso()
        _save_catalog(catalogs_dir, data)

        return jsonify({
            "status":     "saved",
            "catalog_id": catalog_id,
            "sku":        sku,
            "created":    created,
        })


    @app.route("/api/catalogs/<catalog_id>/products/<sku>", methods=["DELETE"])
    def delete_product(catalog_id, sku):
        """Remove a single product from a catalog by SKU."""
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404

        original = data.get("products", [])
        filtered = [p for p in original if p.get("sku") != sku]

        if len(filtered) == len(original):
            return jsonify({"error": f"SKU '{sku}' not found in catalog '{catalog_id}'"}), 404

        data["products"]   = filtered
        data["updated_at"] = _now_iso()
        _save_catalog(catalogs_dir, data)

        return jsonify({"status": "deleted", "catalog_id": catalog_id, "sku": sku})


    @app.route("/api/catalogs/<catalog_id>/export", methods=["GET"])
    def export_catalog(catalog_id):
        """
        Return the full catalog JSON as a downloadable file.
        """
        data = _load_catalog(catalogs_dir, catalog_id)
        if not data:
            return jsonify({"error": f"catalog '{catalog_id}' not found"}), 404

        from flask import Response
        return Response(
            json.dumps(data, indent=2),
            mimetype="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{catalog_id}.json"'
            }
        )


    @app.route("/api/catalogs/import", methods=["POST"])
    def import_catalog():
        """
        Import a catalog from a JSON file upload or raw JSON body.
        Validates structure before writing.
        """
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        if "products" not in data or not isinstance(data["products"], list):
            return jsonify({"error": "catalog must have a 'products' array"}), 400
        if not data.get("name"):
            return jsonify({"error": "catalog must have a 'name' field"}), 400

        # Validate all products
        product_errors = []
        for i, p in enumerate(data["products"]):
            errs = _validate_product(p)
            if errs:
                product_errors.append(f"product[{i}] ({p.get('sku','?')}): {'; '.join(errs)}")

        if product_errors:
            return jsonify({
                "error":   "Product validation failed",
                "details": product_errors[:10],
            }), 400

        catalog_id = (data.get("catalog_id") or "").strip() or _catalog_id_from_name(data["name"])
        existing   = _load_catalog(catalogs_dir, catalog_id)

        catalog = {
            "catalog_id":  catalog_id,
            "name":        data["name"],
            "vendor":      data.get("vendor", ""),
            "active":      data.get("active", True),
            "version":     data.get("version", ""),
            "description": data.get("description", ""),
            "products":    data["products"],
            "created_at":  existing.get("created_at", _now_iso()) if existing else _now_iso(),
            "updated_at":  _now_iso(),
        }

        _save_catalog(catalogs_dir, catalog)
        return jsonify({
            "status":        "imported",
            "catalog_id":    catalog_id,
            "product_count": len(catalog["products"]),
            "replaced":      bool(existing),
        })
