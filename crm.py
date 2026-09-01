"""
crm.py
──────
CRM module — settings, quotes, invoices, and clients.
All Flask routes registered via register_crm_routes() called once from server.py.

SQLite-backed. Every route's URL, request body shape, and response JSON
shape is unchanged from the original flat-JSON-file version, so the
existing frontend (app.html) works against this without modification.
"""

import json
import uuid
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from flask import jsonify, request, Response

from db import get_connection


# ── Module-level helpers ────────────────────────────────────────────────────

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def client_id_from_name(name: str) -> str:
    """
    Generate a stable client_id from a business name.
    e.g. "Acme Plumbing Co." → "acme-plumbing-co"
    """
    slug = (name or "").lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = slug.strip("-")
    return slug or "client"


def merge_settings(saved: dict, defaults: dict = None) -> dict:
    """Deep-merge saved settings onto defaults so new keys always exist."""
    if defaults is None:
        # Fallback for direct/standalone calls to merge_settings() that
        # don't pass explicit defaults (server.py's normal call path
        # always does, via DEFAULT_SETTINGS). Business info is left blank
        # here too — it's filled in from Settings on first launch and
        # saved to the database from then on, not seeded from config.
        defaults = {
            "rates": {"standard": 125, "after_hours": 175, "project_mgmt": 100},
            "business": {"name": "Your Business Name", "tagline": "",
                         "email": "", "phone": "", "location": ""},
        }
    merged = {
        "rates":    {**defaults.get("rates", {}),    **saved.get("rates",    {})},
        "business": {**defaults.get("business", {}), **saved.get("business", {})},
    }
    return merged


# Module-level DB connection — set by register_crm_routes() at startup.
DB = None
INVOICE_STATUSES = ("draft", "sent", "partial", "paid", "void")
PAYMENT_METHODS  = ("cash", "check", "credit_card", "bank_transfer",
                    "zelle", "venmo", "other")


# ── Row <-> JSON shape helpers ──────────────────────────────────────────────
# These translate between SQL rows and the exact dict shapes the frontend
# posts/expects (embedded "client" block, bom_rows/labor_rows, etc.)

def _client_block(row: dict) -> dict:
    """Rebuild the embedded client{} snapshot block from a quote/invoice row."""
    return {
        "name":       row.get("client_name", ""),
        "contact":    row.get("client_contact", ""),
        "contact_id": row.get("client_contact_id"),
        "addr":       row.get("client_address", ""),
        "phone":      row.get("client_phone", ""),
        "job":        row.get("client_job", ""),
    }


def _resolve_contact(conn, contact_id) -> dict | None:
    """
    Look up a contact by id and return it in frontend shape (label/name/
    email/phone/is_primary), or None if unset/not found. Used so a saved
    quote/invoice can show full contact detail (role, email) on print
    without the frontend needing a second round-trip.
    """
    if not contact_id:
        return None
    row = conn.execute(
        "SELECT contact_id, name, role, email, phone, is_primary FROM contacts WHERE contact_id = ?",
        (contact_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "contact_id": row["contact_id"],
        "name":       row["name"],
        "label":      row["role"],
        "email":      row["email"],
        "phone":      row["phone"],
        "is_primary": bool(row["is_primary"]),
    }


def _bom_rows(conn, table: str, doc_id_col: str, doc_id: str) -> list:
    rows = conn.execute(
        f"SELECT sku, name, qty, unit_cost, margin_pct, unit_price, extended "
        f"FROM {table} WHERE {doc_id_col} = ? ORDER BY sort_order",
        (doc_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _labor_rows(conn, table: str, doc_id_col: str, doc_id: str) -> list:
    rows = conn.execute(
        f"SELECT task, type, qty, rate FROM {table} "
        f"WHERE {doc_id_col} = ? ORDER BY sort_order",
        (doc_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _replace_bom_rows(conn, table: str, doc_id_col: str, doc_id: str, rows: list):
    conn.execute(f"DELETE FROM {table} WHERE {doc_id_col} = ?", (doc_id,))
    for i, r in enumerate(rows or []):
        conn.execute(
            f"""INSERT INTO {table}
                ({doc_id_col}, sort_order, sku, name, qty, unit_cost, margin_pct, unit_price, extended)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                doc_id, i,
                r.get("sku", ""), r.get("name", ""),
                float(r.get("qty", 1) or 0), float(r.get("unit_cost", 0) or 0),
                float(r.get("margin_pct", 25) or 0),
                float(r.get("unit_price", 0) or 0), float(r.get("extended", 0) or 0),
            ),
        )


def _replace_labor_rows(conn, table: str, doc_id_col: str, doc_id: str, rows: list):
    conn.execute(f"DELETE FROM {table} WHERE {doc_id_col} = ?", (doc_id,))
    for i, r in enumerate(rows or []):
        conn.execute(
            f"""INSERT INTO {table}
                ({doc_id_col}, sort_order, task, type, qty, rate)
                VALUES (?, ?, ?, ?, ?, ?)""",
            (
                doc_id, i,
                r.get("task", ""), r.get("type", "hourly"),
                float(r.get("qty", 1) or 0), float(r.get("rate", 125) or 0),
            ),
        )


def _ensure_job(conn, job_title: str, client_id: str | None) -> str | None:
    """
    Find-or-create a job row for a free-text job title tied to a client.
    Mirrors the migration script's logic so quotes/invoices sharing the
    same client + job title land on the same job_id.
    """
    job_title = (job_title or "").strip()
    if not job_title:
        return None
    row = conn.execute(
        "SELECT job_id FROM jobs WHERE title = ? AND "
        "(client_id = ? OR (client_id IS NULL AND ? IS NULL))",
        (job_title, client_id, client_id),
    ).fetchone()
    if row:
        return row["job_id"]
    job_id = f"JOB-{uuid.uuid4().hex[:8]}"
    conn.execute(
        "INSERT INTO jobs (job_id, client_id, title) VALUES (?, ?, ?)",
        (job_id, client_id, job_title),
    )
    return job_id


def compute_invoice_totals(data: dict) -> dict:
    """
    Recalculate amounts_due, amount_paid, balance from a payments list.
    Mutates data in place and returns it. Operates on the in-memory dict
    shape (used while a save is in flight, before/after DB round-trip).
    """
    grand_total  = float(data.get("grand_total", 0))
    raw_pct      = data.get("deposit_pct")
    deposit_pct  = float(raw_pct) if raw_pct is not None else 50.0
    deposit_due  = round(grand_total * deposit_pct / 100, 2)
    balance_due  = round(grand_total - deposit_due, 2)
    amount_paid  = round(sum(float(p.get("amount", 0)) for p in data.get("payments", [])), 2)
    remaining    = round(grand_total - amount_paid, 2)

    status = data.get("status", "draft")
    if status not in ("void",):
        if amount_paid <= 0:
            status = data.get("status", "draft")
        elif amount_paid >= grand_total:
            status = "paid"
        elif amount_paid > 0:
            status = "partial"

    data["deposit_due"]      = deposit_due
    data["balance_due"]      = balance_due
    data["amount_paid"]      = amount_paid
    data["amount_remaining"] = max(0, remaining)
    data["status"]           = status
    return data


def find_doc_owner(conn, doc_type: str, doc_id: str) -> str | None:
    """Return the client_id that owns this quote/invoice, or None."""
    table = "quotes" if doc_type == "quote" else "invoices"
    id_col = "quote_id" if doc_type == "quote" else "invoice_id"
    row = conn.execute(
        f"SELECT client_id FROM {table} WHERE {id_col} = ?", (doc_id,)
    ).fetchone()
    return row["client_id"] if row and row["client_id"] else None


def link_doc_to_client(conn, client_id: str, doc_type: str, doc_id: str) -> tuple[bool, str]:
    """
    Set a quote/invoice's client_id FK. Enforces single-owner: a doc can
    only belong to one client (matches the old JSON-list behavior).
    """
    client = conn.execute(
        "SELECT client_id FROM clients WHERE client_id = ?", (client_id,)
    ).fetchone()
    if not client:
        return False, f"client '{client_id}' not found"

    table = "quotes" if doc_type == "quote" else "invoices"
    id_col = "quote_id" if doc_type == "quote" else "invoice_id"
    doc = conn.execute(f"SELECT client_id FROM {table} WHERE {id_col} = ?", (doc_id,)).fetchone()
    if not doc:
        return False, f"{doc_type} '{doc_id}' not found"

    current_owner = doc["client_id"]
    if current_owner == client_id:
        return True, "already linked"
    if current_owner:
        owner_row = conn.execute(
            "SELECT company, name FROM clients WHERE client_id = ?", (current_owner,)
        ).fetchone()
        owner_name = (owner_row or {}).get("company") or (owner_row or {}).get("name", current_owner)
        return False, f"{doc_id} is already linked to '{owner_name}' ({current_owner}). Unlink it there first."

    conn.execute(
        f"UPDATE {table} SET client_id = ? WHERE {id_col} = ?", (client_id, doc_id)
    )
    conn.execute(
        "UPDATE clients SET updated_at = ? WHERE client_id = ?", (now_iso(), client_id)
    )
    return True, "linked"


def unlink_doc_from_client(conn, client_id: str, doc_type: str, doc_id: str) -> None:
    """Clear a quote/invoice's client_id FK if it currently points at client_id."""
    table = "quotes" if doc_type == "quote" else "invoices"
    id_col = "quote_id" if doc_type == "quote" else "invoice_id"
    conn.execute(
        f"UPDATE {table} SET client_id = NULL WHERE {id_col} = ? AND client_id = ?",
        (doc_id, client_id),
    )
    conn.execute(
        "UPDATE clients SET updated_at = ? WHERE client_id = ?", (now_iso(), client_id)
    )


def client_revenue_summary(conn, client_id: str) -> dict:
    """Compute lifetime revenue stats for a client from their linked invoices."""
    row = conn.execute(
        """SELECT
             COALESCE(SUM(CASE WHEN status != 'void' THEN grand_total ELSE 0 END), 0) AS lifetime_billed,
             COALESCE(SUM(CASE WHEN status != 'void' THEN amount_paid ELSE 0 END), 0) AS total_paid,
             COALESCE(SUM(CASE WHEN status != 'void' THEN amount_remaining ELSE 0 END), 0) AS outstanding
           FROM invoices WHERE client_id = ?""",
        (client_id,),
    ).fetchone()
    if not row:
        return {}
    return {
        "lifetime_billed": round(row["lifetime_billed"], 2),
        "total_paid":      round(row["total_paid"], 2),
        "outstanding":     round(row["outstanding"], 2),
    }


# ── Route registration ──────────────────────────────────────────────────────

def register_crm_routes(app, db_path: Path, settings_file: Path,
                        default_settings: dict, sessions: dict) -> None:
    """
    Register all CRM routes on the Flask app.
    Called once from server.py at startup.

    db_path: path to the SQLite database file (replaces the old `dirs` dict
    of quotes/invoices/clients directories).
    """
    global DB
    DB = get_connection(db_path)
    conn = DB

    # ─── Settings ─────────────────────────────────────────────────────────────

    @app.route("/api/settings", methods=["GET"])
    def get_settings():
        row = conn.execute("SELECT rates_json, business_json FROM settings WHERE id = 1").fetchone()
        if row:
            saved = {
                "rates":    json.loads(row["rates_json"] or "{}"),
                "business": json.loads(row["business_json"] or "{}"),
            }
            return jsonify(merge_settings(saved, default_settings))
        return jsonify(default_settings)


    @app.route("/api/settings", methods=["POST"])
    def save_settings():
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        for key in ("standard", "after_hours", "project_mgmt"):
            val = data.get("rates", {}).get(key)
            if val is not None and not isinstance(val, (int, float)):
                return jsonify({"error": f"rates.{key} must be a number"}), 400

        conn.execute(
            """INSERT INTO settings (id, rates_json, business_json, updated_at)
               VALUES (1, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 rates_json = excluded.rates_json,
                 business_json = excluded.business_json,
                 updated_at = excluded.updated_at""",
            (json.dumps(data.get("rates", {})), json.dumps(data.get("business", {})), now_iso()),
        )
        conn.commit()
        return jsonify({"status": "saved", "settings": data})


    # ─── Quotes ───────────────────────────────────────────────────────────────

    def _load_quote_full(quote_id: str) -> dict | None:
        """Rebuild a quote's full JSON shape (as the old file-based version returned it)."""
        row = conn.execute("SELECT * FROM quotes WHERE quote_id = ?", (quote_id,)).fetchone()
        if not row:
            return None

        revisions = []
        for r in conn.execute(
            "SELECT snapshot_json FROM quote_revisions WHERE quote_id = ? ORDER BY id",
            (quote_id,),
        ).fetchall():
            revisions.append(json.loads(r["snapshot_json"]))

        return {
            "quote_id":    row["quote_id"],
            "client_id":   row["client_id"] or "",
            "client":      _client_block(row),
            "resolved_contact": _resolve_contact(conn, row.get("client_contact_id")),
            "bom_rows":    _bom_rows(conn, "quote_bom_rows", "quote_id", quote_id),
            "labor_rows":  _labor_rows(conn, "quote_labor_rows", "quote_id", quote_id),
            "terms":       row["terms"],
            "tax_rate":    row["tax_rate"],
            "tax_hw":      bool(row["tax_hw"]),
            "tax_lab":     bool(row["tax_lab"]),
            "grand_total": row["grand_total"],
            "business":    json.loads(row["business_json"] or "{}"),
            "transcript":  json.loads(row["transcript_json"]) if row["transcript_json"] else None,
            "revisions":   revisions,
            "revision":    row["revision"],
            "saved_at":    row["saved_at"],
        }


    def _save_quote_full(data: dict) -> dict:
        """
        Insert/update a quote from the full JSON payload shape.
        Archives the current DB state as a revision first, if it exists.
        Returns the saved data with revision/saved_at populated.
        """
        quote_id = data["quote_id"]
        existing = _load_quote_full(quote_id)

        if existing:
            prev_snapshot = {k: v for k, v in existing.items() if k != "revisions"}
            prev_snapshot["revision_label"] = (
                f"Rev {existing.get('revision', 1)} — {existing.get('saved_at', '')[:10]}"
            )
            conn.execute(
                """INSERT INTO quote_revisions
                   (quote_id, revision_number, revision_label, snapshot_json, saved_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    quote_id, existing.get("revision", 1), prev_snapshot["revision_label"],
                    json.dumps(prev_snapshot), existing.get("saved_at", ""),
                ),
            )
            revision_count = conn.execute(
                "SELECT COUNT(*) AS n FROM quote_revisions WHERE quote_id = ?", (quote_id,)
            ).fetchone()["n"]
        else:
            revision_count = 0

        data["revision"] = revision_count + 1
        data["saved_at"] = now_iso()

        client = data.get("client", {}) or {}
        client_id = (data.get("client_id") or "").strip() or None
        job_id = _ensure_job(conn, client.get("job", ""), client_id)

        conn.execute(
            """INSERT INTO quotes
               (quote_id, client_id, job_id, client_name, client_contact, client_contact_id,
                client_address, client_phone, client_job, terms, tax_rate,
                tax_hw, tax_lab, grand_total, business_json, transcript_json,
                revision, saved_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       COALESCE((SELECT created_at FROM quotes WHERE quote_id = ?), ?))
               ON CONFLICT(quote_id) DO UPDATE SET
                 client_id=excluded.client_id, job_id=excluded.job_id,
                 client_name=excluded.client_name, client_contact=excluded.client_contact,
                 client_contact_id=excluded.client_contact_id,
                 client_address=excluded.client_address, client_phone=excluded.client_phone,
                 client_job=excluded.client_job, terms=excluded.terms, tax_rate=excluded.tax_rate,
                 tax_hw=excluded.tax_hw, tax_lab=excluded.tax_lab, grand_total=excluded.grand_total,
                 business_json=excluded.business_json, transcript_json=excluded.transcript_json,
                 revision=excluded.revision, saved_at=excluded.saved_at""",
            (
                quote_id, client_id, job_id,
                client.get("name", ""), client.get("contact", ""), client.get("contact_id") or None,
                client.get("addr", ""), client.get("phone", ""), client.get("job", ""),
                data.get("terms", ""), float(data.get("tax_rate", 0) or 0),
                1 if data.get("tax_hw", True) else 0,
                1 if data.get("tax_lab", False) else 0,
                float(data.get("grand_total", 0) or 0),
                json.dumps(data.get("business", {})),
                json.dumps(data.get("transcript")) if data.get("transcript") else None,
                data["revision"], data["saved_at"],
                quote_id, data["saved_at"],
            ),
        )

        _replace_bom_rows(conn, "quote_bom_rows", "quote_id", quote_id, data.get("bom_rows", []))
        _replace_labor_rows(conn, "quote_labor_rows", "quote_id", quote_id, data.get("labor_rows", []))

        if client_id:
            link_doc_to_client(conn, client_id, "quote", quote_id)

        conn.commit()
        return data


    @app.route("/api/quotes", methods=["GET"])
    def list_quotes():
        """Return a summary list of all saved quotes, newest first."""
        rows = conn.execute(
            """SELECT q.quote_id, q.client_name, q.client_job, q.grand_total,
                      q.revision, q.saved_at,
                      (SELECT COUNT(*) FROM quote_revisions WHERE quote_id = q.quote_id) AS rev_count
               FROM quotes q ORDER BY q.saved_at DESC"""
        ).fetchall()
        quotes = [
            {
                "quote_id":       r["quote_id"],
                "client":         r["client_name"] or "—",
                "job":            r["client_job"] or "—",
                "grand_total":    r["grand_total"],
                "revision":       r["revision"],
                "saved_at":       r["saved_at"],
                "revision_count": r["rev_count"] + 1,
            }
            for r in rows
        ]
        return jsonify({"quotes": quotes})


    @app.route("/api/quotes", methods=["POST"])
    def save_quote():
        """
        Save a quote. If the quote_id already exists, the current state
        is pushed onto the revisions stack before overwriting.
        """
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        quote_id = data.get("quote_id", "").strip()
        if not quote_id:
            return jsonify({"error": "quote_id is required"}), 400
        data["quote_id"] = quote_id

        data = _save_quote_full(data)

        return jsonify({
            "status":   "saved",
            "quote_id": quote_id,
            "revision": data["revision"],
            "saved_at": data["saved_at"],
        })


    @app.route("/api/quotes/<quote_id>", methods=["GET"])
    def get_quote(quote_id):
        """Load a quote's current state."""
        data = _load_quote_full(quote_id)
        if not data:
            return jsonify({"error": f"quote '{quote_id}' not found"}), 404
        return jsonify(data)


    @app.route("/api/quotes/<quote_id>", methods=["DELETE"])
    def delete_quote(quote_id):
        """Permanently delete a quote (and its revisions/line items via cascade)."""
        row = conn.execute("SELECT 1 FROM quotes WHERE quote_id = ?", (quote_id,)).fetchone()
        if not row:
            return jsonify({"error": f"quote '{quote_id}' not found"}), 404
        conn.execute("DELETE FROM quotes WHERE quote_id = ?", (quote_id,))
        conn.commit()
        return jsonify({"status": "deleted", "quote_id": quote_id})


    @app.route("/api/quotes/<quote_id>/revisions", methods=["GET"])
    def get_revisions(quote_id):
        """List all revisions for a quote (current + history)."""
        data = _load_quote_full(quote_id)
        if not data:
            return jsonify({"error": f"quote '{quote_id}' not found"}), 404

        summary = []
        for rev in data.get("revisions", []):
            summary.append({
                "revision":       rev.get("revision", "?"),
                "revision_label": rev.get("revision_label", ""),
                "saved_at":       rev.get("saved_at", ""),
                "client":         rev.get("client", {}).get("name", "—"),
                "grand_total":    rev.get("grand_total", 0),
                "is_current":     False,
            })
        summary.append({
            "revision":       data.get("revision", 1),
            "revision_label": f"Rev {data.get('revision', 1)} — {data.get('saved_at', '')[:10]} (current)",
            "saved_at":       data.get("saved_at", ""),
            "client":         data.get("client", {}).get("name", "—"),
            "grand_total":    data.get("grand_total", 0),
            "is_current":     True,
        })
        return jsonify({"quote_id": quote_id, "revisions": summary})


    @app.route("/api/quotes/<quote_id>/revisions/restore", methods=["POST"])
    def restore_revision(quote_id):
        """
        Restore a historical revision as the new current state.
        Body: { "revision": <int> }
        """
        body = request.get_json(silent=True) or {}
        target_rev = body.get("revision")
        if target_rev is None:
            return jsonify({"error": "revision number required"}), 400

        data = _load_quote_full(quote_id)
        if not data:
            return jsonify({"error": f"quote '{quote_id}' not found"}), 404

        history = data.get("revisions", [])
        target = next((r for r in history if r.get("revision") == target_rev), None)
        if not target:
            return jsonify({"error": f"revision {target_rev} not found"}), 404

        # Archive current before restoring
        current_snapshot = {k: v for k, v in data.items() if k != "revisions"}
        current_snapshot["revision_label"] = (
            f"Rev {data.get('revision', '?')} — {data.get('saved_at', '')[:10]}"
        )
        conn.execute(
            """INSERT INTO quote_revisions
               (quote_id, revision_number, revision_label, snapshot_json, saved_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                quote_id, data.get("revision", 1), current_snapshot["revision_label"],
                json.dumps(current_snapshot), data.get("saved_at", ""),
            ),
        )

        # Remove target from the revisions table (it becomes current)
        conn.execute(
            "DELETE FROM quote_revisions WHERE quote_id = ? AND revision_number = ? "
            "AND snapshot_json = ?",
            (quote_id, target_rev, json.dumps(target)),
        )

        # Mirror the original file-based logic exactly: the archived current
        # snapshot is appended to history BEFORE filtering out the target, so
        # it counts toward the new revision number even though its own
        # revision_number is superseded.
        history_with_archived_current = history + [current_snapshot]
        remaining = [r for r in history_with_archived_current if r.get("revision") != target_rev]
        restored = {k: v for k, v in target.items() if k not in ("revision_label",)}
        restored["revision"] = max((r.get("revision", 0) for r in remaining), default=0) + 1
        restored["saved_at"] = now_iso()
        restored["quote_id"] = quote_id

        # Rewrite quotes row + bom/labor rows from the restored snapshot,
        # without re-archiving (we already archived the pre-restore state above).
        client = restored.get("client", {}) or {}
        client_id = (restored.get("client_id") or "").strip() or None
        job_id = _ensure_job(conn, client.get("job", ""), client_id)

        conn.execute(
            """UPDATE quotes SET
                 client_id=?, job_id=?, client_name=?, client_contact=?, client_contact_id=?,
                 client_address=?, client_phone=?, client_job=?, terms=?, tax_rate=?, tax_hw=?, tax_lab=?,
                 grand_total=?, business_json=?, transcript_json=?, revision=?, saved_at=?
               WHERE quote_id=?""",
            (
                client_id, job_id, client.get("name", ""), client.get("contact", ""), client.get("contact_id") or None,
                client.get("addr", ""), client.get("phone", ""), client.get("job", ""),
                restored.get("terms", ""), float(restored.get("tax_rate", 0) or 0),
                1 if restored.get("tax_hw", True) else 0,
                1 if restored.get("tax_lab", False) else 0,
                float(restored.get("grand_total", 0) or 0),
                json.dumps(restored.get("business", {})),
                json.dumps(restored.get("transcript")) if restored.get("transcript") else None,
                restored["revision"], restored["saved_at"], quote_id,
            ),
        )
        _replace_bom_rows(conn, "quote_bom_rows", "quote_id", quote_id, restored.get("bom_rows", []))
        _replace_labor_rows(conn, "quote_labor_rows", "quote_id", quote_id, restored.get("labor_rows", []))
        conn.commit()

        return jsonify({
            "status":        "restored",
            "quote_id":      quote_id,
            "restored_from": target_rev,
            "new_revision":  restored["revision"],
        })


    # ─── Invoices ─────────────────────────────────────────────────────────────

    def _load_invoice_full(invoice_id: str) -> dict | None:
        """Rebuild an invoice's full JSON shape (as the old file-based version returned it)."""
        row = conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
        if not row:
            return None

        payments = [
            {
                "payment_id":  p["payment_id"],
                "amount":      p["amount"],
                "method":      p["method"],
                "date":        p["payment_date"],
                "note":        p["note"],
                "recorded_at": p["recorded_at"],
            }
            for p in conn.execute(
                "SELECT * FROM payments WHERE invoice_id = ? ORDER BY recorded_at",
                (invoice_id,),
            ).fetchall()
        ]

        revisions = [
            json.loads(r["snapshot_json"])
            for r in conn.execute(
                "SELECT snapshot_json FROM invoice_revisions WHERE invoice_id = ? ORDER BY id",
                (invoice_id,),
            ).fetchall()
        ]

        return {
            "invoice_id":       row["invoice_id"],
            "source_quote_id":  row["source_quote_id"] or "",
            "client_id":        row["client_id"] or "",
            "client":           _client_block(row),
            "resolved_contact": _resolve_contact(conn, row.get("client_contact_id")),
            "dates": {
                "invoice_date": row["invoice_date"],
                "due_date":     row["due_date"],
            },
            "bom_rows":         _bom_rows(conn, "invoice_bom_rows", "invoice_id", invoice_id),
            "labor_rows":       _labor_rows(conn, "invoice_labor_rows", "invoice_id", invoice_id),
            "terms":            row["terms"],
            "tax_rate":         row["tax_rate"],
            "tax_hw":           bool(row["tax_hw"]),
            "tax_lab":          bool(row["tax_lab"]),
            "grand_total":      row["grand_total"],
            "deposit_pct":      row["deposit_pct"],
            "deposit_due":      row["deposit_due"],
            "balance_due":      row["balance_due"],
            "amount_paid":      row["amount_paid"],
            "amount_remaining": row["amount_remaining"],
            "status":           row["status"],
            "payments":         payments,
            "notes":            row["notes"],
            "business":         json.loads(row["business_json"] or "{}"),
            "revisions":        revisions,
            "revision":         row["revision"],
            "saved_at":         row["saved_at"],
        }


    def _archive_invoice_revision(invoice_id: str, data: dict):
        """Push the given (pre-change) invoice state onto invoice_revisions."""
        snapshot = {k: v for k, v in data.items() if k != "revisions"}
        snapshot["revision_label"] = (
            f"Rev {data.get('revision', 1)} — {data.get('saved_at', '')[:10]} — "
            f"{data.get('status', 'draft').upper()}"
        )
        conn.execute(
            """INSERT INTO invoice_revisions
               (invoice_id, revision_number, revision_label, snapshot_json, saved_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                invoice_id, data.get("revision", 1), snapshot["revision_label"],
                json.dumps(snapshot), data.get("saved_at", ""),
            ),
        )


    def _write_invoice_row(data: dict):
        """Write/overwrite the invoices table row (and bom/labor rows) from a full dict."""
        invoice_id = data["invoice_id"]
        client = data.get("client", {}) or {}
        client_id = (data.get("client_id") or "").strip() or None
        job_id = _ensure_job(conn, client.get("job", ""), client_id)
        dates = data.get("dates", {}) or {}

        conn.execute(
            """INSERT INTO invoices
               (invoice_id, source_quote_id, client_id, job_id, client_name, client_contact,
                client_contact_id, client_address, client_phone, client_job, invoice_date, due_date, terms,
                tax_rate, tax_hw, tax_lab, grand_total, deposit_pct, deposit_due, balance_due,
                amount_paid, amount_remaining, status, notes, business_json, revision,
                saved_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       COALESCE((SELECT created_at FROM invoices WHERE invoice_id = ?), ?))
               ON CONFLICT(invoice_id) DO UPDATE SET
                 source_quote_id=excluded.source_quote_id, client_id=excluded.client_id,
                 job_id=excluded.job_id, client_name=excluded.client_name,
                 client_contact=excluded.client_contact, client_contact_id=excluded.client_contact_id,
                 client_address=excluded.client_address,
                 client_phone=excluded.client_phone, client_job=excluded.client_job,
                 invoice_date=excluded.invoice_date, due_date=excluded.due_date,
                 terms=excluded.terms, tax_rate=excluded.tax_rate, tax_hw=excluded.tax_hw,
                 tax_lab=excluded.tax_lab, grand_total=excluded.grand_total,
                 deposit_pct=excluded.deposit_pct, deposit_due=excluded.deposit_due,
                 balance_due=excluded.balance_due, amount_paid=excluded.amount_paid,
                 amount_remaining=excluded.amount_remaining, status=excluded.status,
                 notes=excluded.notes, business_json=excluded.business_json,
                 revision=excluded.revision, saved_at=excluded.saved_at""",
            (
                invoice_id, data.get("source_quote_id") or None, client_id, job_id,
                client.get("name", ""), client.get("contact", ""), client.get("contact_id") or None,
                client.get("addr", ""), client.get("phone", ""), client.get("job", ""),
                dates.get("invoice_date", ""), dates.get("due_date", ""),
                data.get("terms", ""), float(data.get("tax_rate", 0) or 0),
                1 if data.get("tax_hw", True) else 0,
                1 if data.get("tax_lab", False) else 0,
                float(data.get("grand_total", 0) or 0),
                float(data.get("deposit_pct", 50) or 0),
                float(data.get("deposit_due", 0) or 0),
                float(data.get("balance_due", 0) or 0),
                float(data.get("amount_paid", 0) or 0),
                float(data.get("amount_remaining", 0) or 0),
                data.get("status", "draft"), data.get("notes", ""),
                json.dumps(data.get("business", {})),
                data["revision"], data["saved_at"],
                invoice_id, data["saved_at"],
            ),
        )
        _replace_bom_rows(conn, "invoice_bom_rows", "invoice_id", invoice_id, data.get("bom_rows", []))
        _replace_labor_rows(conn, "invoice_labor_rows", "invoice_id", invoice_id, data.get("labor_rows", []))

        if client_id:
            link_doc_to_client(conn, client_id, "invoice", invoice_id)


    @app.route("/api/invoices", methods=["GET"])
    def list_invoices():
        """
        Return summary of all invoices, newest first.
        Optional ?status= filter (draft|sent|partial|paid|void).
        """
        status_filter = request.args.get("status", "").lower()
        query = """SELECT i.invoice_id, i.source_quote_id, i.client_name, i.client_job,
                          i.status, i.grand_total, i.amount_paid, i.amount_remaining,
                          i.revision, i.saved_at, i.due_date,
                          (SELECT COUNT(*) FROM invoice_revisions WHERE invoice_id = i.invoice_id) AS rev_count
                   FROM invoices i"""
        params = ()
        if status_filter:
            query += " WHERE i.status = ?"
            params = (status_filter,)
        query += " ORDER BY i.saved_at DESC"

        rows = conn.execute(query, params).fetchall()
        invoices = [
            {
                "invoice_id":       r["invoice_id"],
                "quote_id":         r["source_quote_id"] or "",
                "client":           r["client_name"] or "—",
                "job":              r["client_job"] or "—",
                "status":           r["status"],
                "grand_total":      r["grand_total"],
                "amount_paid":      r["amount_paid"],
                "amount_remaining": r["amount_remaining"],
                "revision":         r["revision"],
                "revision_count":   r["rev_count"] + 1,
                "saved_at":         r["saved_at"],
                "due_date":         r["due_date"] or "",
            }
            for r in rows
        ]
        return jsonify({"invoices": invoices})


    @app.route("/api/invoices", methods=["POST"])
    def save_invoice():
        """
        Save an invoice. Archives current state as a revision if it already
        exists. Recalculates payment totals on every save.
        """
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        invoice_id = data.get("invoice_id", "").strip()
        if not invoice_id:
            return jsonify({"error": "invoice_id is required"}), 400

        status = data.get("status", "draft")
        if status not in INVOICE_STATUSES:
            return jsonify({"error": f"invalid status '{status}'"}), 400

        existing = _load_invoice_full(invoice_id)
        if existing:
            _archive_invoice_revision(invoice_id, existing)
            revision_count = conn.execute(
                "SELECT COUNT(*) AS n FROM invoice_revisions WHERE invoice_id = ?", (invoice_id,)
            ).fetchone()["n"]
        else:
            revision_count = 0

        data["invoice_id"] = invoice_id
        data["revision"] = revision_count + 1
        data["saved_at"] = now_iso()

        compute_invoice_totals(data)
        _write_invoice_row(data)
        conn.commit()

        return jsonify({
            "status":           "saved",
            "invoice_id":       invoice_id,
            "revision":         data["revision"],
            "inv_status":       data["status"],
            "saved_at":         data["saved_at"],
            "amount_remaining": data["amount_remaining"],
        })


    @app.route("/api/invoices/from-quote/<quote_id>", methods=["POST"])
    def invoice_from_quote(quote_id):
        """
        Create a new invoice pre-populated from a saved quote.
        Body (optional): { "invoice_id": "INV-001", "deposit_pct": 50 }
        """
        quote = _load_quote_full(quote_id)
        if not quote:
            return jsonify({"error": f"quote '{quote_id}' not found"}), 404

        body = request.get_json(silent=True) or {}
        invoice_id = body.get("invoice_id", "").strip()
        if not invoice_id:
            q_num = quote_id.replace("Q-", "").replace("q-", "")
            invoice_id = f"INV-{q_num.zfill(3)}"

        raw_pct = body.get("deposit_pct")
        deposit_pct = float(raw_pct) if raw_pct is not None else 50.0

        due_date = body.get("due_date", "")
        if not due_date:
            due_date = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")

        invoice = {
            "invoice_id":      invoice_id,
            "source_quote_id": quote_id,
            "client_id":       quote.get("client_id", ""),
            "client":          quote.get("client", {}),
            "dates": {
                "invoice_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "due_date":     due_date,
            },
            "bom_rows":    quote.get("bom_rows", []),
            "labor_rows":  quote.get("labor_rows", []),
            "terms":       quote.get("terms", ""),
            "tax_rate":    quote.get("tax_rate", 7.25),
            "tax_hw":      quote.get("tax_hw", True),
            "tax_lab":     quote.get("tax_lab", False),
            "grand_total": quote.get("grand_total", 0),
            "deposit_pct": deposit_pct,
            "status":      "draft",
            "payments":    [],
            "notes":       "",
            "business":    quote.get("business", {}),
            "revision":    1,
            "saved_at":    now_iso(),
        }

        compute_invoice_totals(invoice)
        _write_invoice_row(invoice)
        conn.commit()

        return jsonify(invoice)


    @app.route("/api/invoices/<invoice_id>", methods=["GET"])
    def get_invoice(invoice_id):
        """Load an invoice's current state."""
        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404
        return jsonify(data)


    @app.route("/api/invoices/<invoice_id>", methods=["DELETE"])
    def delete_invoice(invoice_id):
        """Permanently delete an invoice (payments/revisions/line items cascade)."""
        row = conn.execute("SELECT 1 FROM invoices WHERE invoice_id = ?", (invoice_id,)).fetchone()
        if not row:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404
        conn.execute("DELETE FROM invoices WHERE invoice_id = ?", (invoice_id,))
        conn.commit()
        return jsonify({"status": "deleted", "invoice_id": invoice_id})


    @app.route("/api/invoices/<invoice_id>/status", methods=["POST"])
    def update_invoice_status(invoice_id):
        """Update invoice status without a full save. Body: { "status": "sent" }"""
        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404

        body = request.get_json(silent=True) or {}
        status = body.get("status", "").lower()
        if status not in INVOICE_STATUSES:
            return jsonify({"error": f"invalid status. Must be one of: {', '.join(INVOICE_STATUSES)}"}), 400

        _archive_invoice_revision(invoice_id, data)
        revision_count = conn.execute(
            "SELECT COUNT(*) AS n FROM invoice_revisions WHERE invoice_id = ?", (invoice_id,)
        ).fetchone()["n"]

        conn.execute(
            "UPDATE invoices SET status = ?, revision = ?, saved_at = ? WHERE invoice_id = ?",
            (status, revision_count + 1, now_iso(), invoice_id),
        )
        conn.commit()

        return jsonify({"status": "updated", "invoice_id": invoice_id, "inv_status": status})


    @app.route("/api/invoices/<invoice_id>/payments", methods=["POST"])
    def add_payment(invoice_id):
        """
        Record a payment against an invoice.
        Body: { "amount": <number>, "method": "...", "date": "YYYY-MM-DD", "note": "..." }
        """
        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404

        body = request.get_json(silent=True) or {}
        amount = float(body.get("amount", 0))
        method = body.get("method", "other").lower()
        date = body.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        note = body.get("note", "")

        if amount <= 0:
            return jsonify({"error": "amount must be greater than 0"}), 400
        if method not in PAYMENT_METHODS:
            return jsonify({"error": f"invalid method. Must be one of: {', '.join(PAYMENT_METHODS)}"}), 400

        payment = {
            "payment_id": str(uuid.uuid4())[:8],
            "amount":     amount,
            "method":     method,
            "date":       date,
            "note":       note,
            "recorded_at": now_iso(),
        }

        _archive_invoice_revision(invoice_id, data)
        revision_count = conn.execute(
            "SELECT COUNT(*) AS n FROM invoice_revisions WHERE invoice_id = ?", (invoice_id,)
        ).fetchone()["n"]

        conn.execute(
            """INSERT INTO payments (payment_id, invoice_id, amount, method, payment_date, note, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (payment["payment_id"], invoice_id, amount, method, date, note, payment["recorded_at"]),
        )

        data["payments"] = data.get("payments", []) + [payment]
        data["saved_at"] = now_iso()
        data["revision"] = revision_count + 1
        compute_invoice_totals(data)

        conn.execute(
            """UPDATE invoices SET deposit_due=?, balance_due=?, amount_paid=?,
                 amount_remaining=?, status=?, revision=?, saved_at=? WHERE invoice_id=?""",
            (
                data["deposit_due"], data["balance_due"], data["amount_paid"],
                data["amount_remaining"], data["status"], data["revision"], data["saved_at"],
                invoice_id,
            ),
        )
        conn.commit()

        return jsonify({
            "status":           "payment_recorded",
            "invoice_id":       invoice_id,
            "payment":          payment,
            "amount_paid":      data["amount_paid"],
            "amount_remaining": data["amount_remaining"],
            "inv_status":       data["status"],
        })


    @app.route("/api/invoices/<invoice_id>/payments/<payment_id>", methods=["DELETE"])
    def delete_payment(invoice_id, payment_id):
        """Remove a payment record from an invoice."""
        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404

        payments = data.get("payments", [])
        original_count = len(payments)
        payments = [p for p in payments if p.get("payment_id") != payment_id]
        if len(payments) == original_count:
            return jsonify({"error": f"payment '{payment_id}' not found"}), 404

        _archive_invoice_revision(invoice_id, data)
        revision_count = conn.execute(
            "SELECT COUNT(*) AS n FROM invoice_revisions WHERE invoice_id = ?", (invoice_id,)
        ).fetchone()["n"]

        conn.execute("DELETE FROM payments WHERE invoice_id = ? AND payment_id = ?", (invoice_id, payment_id))

        data["payments"] = payments
        data["saved_at"] = now_iso()
        data["revision"] = revision_count + 1
        compute_invoice_totals(data)

        conn.execute(
            """UPDATE invoices SET deposit_due=?, balance_due=?, amount_paid=?,
                 amount_remaining=?, status=?, revision=?, saved_at=? WHERE invoice_id=?""",
            (
                data["deposit_due"], data["balance_due"], data["amount_paid"],
                data["amount_remaining"], data["status"], data["revision"], data["saved_at"],
                invoice_id,
            ),
        )
        conn.commit()

        return jsonify({
            "status":           "payment_deleted",
            "amount_paid":      data["amount_paid"],
            "amount_remaining": data["amount_remaining"],
            "inv_status":       data["status"],
        })


    @app.route("/api/invoices/<invoice_id>/revisions", methods=["GET"])
    def get_invoice_revisions(invoice_id):
        """List full revision history for an invoice."""
        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404

        history = data.get("revisions", [])
        summary = [
            {
                "revision":       r.get("revision", "?"),
                "revision_label": r.get("revision_label", ""),
                "saved_at":       r.get("saved_at", ""),
                "status":         r.get("status", "draft"),
                "grand_total":    r.get("grand_total", 0),
                "amount_paid":    r.get("amount_paid", 0),
                "is_current":     False,
            }
            for r in history
        ]
        summary.append({
            "revision":       data.get("revision", 1),
            "revision_label": f"Rev {data.get('revision', 1)} — {data.get('saved_at', '')[:10]} — {data.get('status','draft').upper()} (current)",
            "saved_at":       data.get("saved_at", ""),
            "status":         data.get("status", "draft"),
            "grand_total":    data.get("grand_total", 0),
            "amount_paid":    data.get("amount_paid", 0),
            "is_current":     True,
        })
        return jsonify({"invoice_id": invoice_id, "revisions": summary})


    @app.route("/api/invoices/<invoice_id>/revisions/restore", methods=["POST"])
    def restore_invoice_revision(invoice_id):
        """Restore a historical invoice revision as current. Body: { "revision": <int> }"""
        body = request.get_json(silent=True) or {}
        target_rev = body.get("revision")
        if target_rev is None:
            return jsonify({"error": "revision number required"}), 400

        data = _load_invoice_full(invoice_id)
        if not data:
            return jsonify({"error": f"invoice '{invoice_id}' not found"}), 404

        history = data.get("revisions", [])
        target = next((r for r in history if r.get("revision") == target_rev), None)
        if not target:
            return jsonify({"error": f"revision {target_rev} not found"}), 404

        current_snapshot = {k: v for k, v in data.items() if k != "revisions"}
        current_snapshot["revision_label"] = (
            f"Rev {data.get('revision', 1)} — {data.get('saved_at', '')[:10]} — "
            f"{data.get('status', 'draft').upper()}"
        )
        _archive_invoice_revision(invoice_id, data)
        conn.execute(
            "DELETE FROM invoice_revisions WHERE invoice_id = ? AND revision_number = ? AND snapshot_json = ?",
            (invoice_id, target_rev, json.dumps(target)),
        )

        # Mirror the original file-based logic exactly: the archived current
        # snapshot counts toward the new revision number.
        history_with_archived_current = history + [current_snapshot]
        remaining = [r for r in history_with_archived_current if r.get("revision") != target_rev]

        restored = {k: v for k, v in target.items() if k != "revision_label"}
        restored["revision"] = max((r.get("revision", 0) for r in remaining), default=0) + 1
        restored["saved_at"] = now_iso()
        restored["invoice_id"] = invoice_id

        compute_invoice_totals(restored)

        # Rewrite invoice row, bom/labor rows, and payments from the restored snapshot.
        _write_invoice_row(restored)
        conn.execute("DELETE FROM payments WHERE invoice_id = ?", (invoice_id,))
        for p in restored.get("payments", []):
            conn.execute(
                """INSERT INTO payments (payment_id, invoice_id, amount, method, payment_date, note, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    p.get("payment_id") or str(uuid.uuid4())[:8], invoice_id,
                    float(p.get("amount", 0)), p.get("method", "other"),
                    p.get("date", ""), p.get("note", ""), p.get("recorded_at", ""),
                ),
            )
        conn.commit()

        return jsonify({
            "status":        "restored",
            "invoice_id":    invoice_id,
            "restored_from": target_rev,
            "new_revision":  restored["revision"],
        })


    # ─── Clients ──────────────────────────────────────────────────────────────

    def _write_contacts(client_id: str, contacts: list):
        """
        Replace a client's contacts. Accepts the frontend's posted shape
        {label, name, phone, email} as well as the DB-native shape
        {role, name, email, phone, is_primary, notes}, and legacy plain strings.
        """
        conn.execute("DELETE FROM contacts WHERE client_id = ?", (client_id,))
        for c in contacts or []:
            if isinstance(c, str):
                conn.execute("INSERT INTO contacts (client_id, name) VALUES (?, ?)", (client_id, c))
                continue
            role = c.get("role", c.get("label", ""))
            conn.execute(
                """INSERT INTO contacts (client_id, name, role, email, phone, is_primary, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    client_id, c.get("name", ""), role, c.get("email", ""), c.get("phone", ""),
                    1 if c.get("is_primary") else 0, c.get("notes", ""),
                ),
            )


    def _read_contacts(client_id: str) -> list:
        """Return contacts in the frontend-facing shape (label instead of role)."""
        rows = conn.execute(
            "SELECT contact_id, name, role, email, phone, is_primary, notes FROM contacts "
            "WHERE client_id = ? ORDER BY is_primary DESC, contact_id",
            (client_id,),
        ).fetchall()
        return [
            {
                "contact_id": r["contact_id"],
                "label":      r["role"],
                "name":       r["name"],
                "email":      r["email"],
                "phone":      r["phone"],
                "is_primary": bool(r["is_primary"]),
                "notes":      r["notes"],
            }
            for r in rows
        ]


    @app.route("/api/clients", methods=["GET"])
    def list_clients():
        """
        Return all clients sorted by name, with revenue summary.
        Optional ?q= text search against name/company.
        """
        query = request.args.get("q", "").lower().strip()
        rows = conn.execute("SELECT * FROM clients ORDER BY client_id").fetchall()

        clients = []
        for row in rows:
            name = (row["name"] or "").lower()
            company = (row["company"] or "").lower()
            if query and query not in name and query not in company:
                continue

            client_id = row["client_id"]
            rev = client_revenue_summary(conn, client_id)
            primary = conn.execute(
                "SELECT phone, email FROM contacts WHERE client_id = ? "
                "ORDER BY is_primary DESC, contact_id LIMIT 1",
                (client_id,),
            ).fetchone() or {}
            quote_count = conn.execute(
                "SELECT COUNT(*) AS n FROM quotes WHERE client_id = ?", (client_id,)
            ).fetchone()["n"]
            invoice_count = conn.execute(
                "SELECT COUNT(*) AS n FROM invoices WHERE client_id = ?", (client_id,)
            ).fetchone()["n"]

            clients.append({
                "client_id":       client_id,
                "name":            row["name"] or "",
                "company":         row["company"] or "",
                "primary_phone":   primary.get("phone", ""),
                "primary_email":   primary.get("email", ""),
                "quote_count":     quote_count,
                "invoice_count":   invoice_count,
                "lifetime_billed": rev.get("lifetime_billed", 0),
                "total_paid":      rev.get("total_paid", 0),
                "outstanding":     rev.get("outstanding", 0),
                "updated_at":      row["updated_at"] or "",
            })
        return jsonify({"clients": clients})


    @app.route("/api/clients", methods=["POST"])
    def create_client():
        """
        Create or update a client.
        If client_id is provided and exists, overwrites (no revision history for clients).
        If client_id is absent, generates one from the name.
        """
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "no data provided"}), 400

        name = (data.get("name") or data.get("company") or "").strip()
        if not name:
            return jsonify({"error": "name or company is required"}), 400

        client_id = data.get("client_id", "").strip()
        if not client_id:
            base = client_id_from_name(data.get("company") or data.get("name", "client"))
            client_id = base
            counter = 2
            while True:
                existing_row = conn.execute(
                    "SELECT company, name FROM clients WHERE client_id = ?", (client_id,)
                ).fetchone()
                if not existing_row:
                    break
                if (existing_row.get("company") or existing_row.get("name", "")) == \
                   (data.get("company") or data.get("name", "")):
                    break
                client_id = f"{base}-{counter}"
                counter += 1

        existing = conn.execute("SELECT created_at FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        created_at = existing["created_at"] if existing else now_iso()

        conn.execute(
            """INSERT INTO clients (client_id, name, company, address, notes, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(client_id) DO UPDATE SET
                 name=excluded.name, company=excluded.company, address=excluded.address,
                 notes=excluded.notes, updated_at=excluded.updated_at""",
            (
                client_id, data.get("name", ""), data.get("company", ""),
                data.get("address", ""), data.get("notes", ""), created_at, now_iso(),
            ),
        )

        if "contacts" in data:
            _write_contacts(client_id, data.get("contacts", []))

        conn.commit()

        return jsonify({
            "status":    "saved",
            "client_id": client_id,
            "created":   not bool(existing),
        })


    @app.route("/api/clients/<client_id>", methods=["GET"])
    def get_client(client_id):
        """Load a client profile with revenue summary and linked doc details."""
        row = conn.execute("SELECT * FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        if not row:
            return jsonify({"error": f"client '{client_id}' not found"}), 404

        linked_quotes = [
            {
                "quote_id":    q["quote_id"],
                "job":         q["client_job"] or "",
                "grand_total": q["grand_total"],
                "saved_at":    q["saved_at"],
                "revision":    q["revision"],
            }
            for q in conn.execute(
                "SELECT quote_id, client_job, grand_total, saved_at, revision "
                "FROM quotes WHERE client_id = ? ORDER BY saved_at DESC",
                (client_id,),
            ).fetchall()
        ]

        linked_invoices = [
            {
                "invoice_id":       i["invoice_id"],
                "job":              i["client_job"] or "",
                "status":           i["status"],
                "grand_total":      i["grand_total"],
                "amount_paid":      i["amount_paid"],
                "amount_remaining": i["amount_remaining"],
                "due_date":         i["due_date"] or "",
                "saved_at":         i["saved_at"],
            }
            for i in conn.execute(
                "SELECT invoice_id, client_job, status, grand_total, amount_paid, "
                "amount_remaining, due_date, saved_at FROM invoices WHERE client_id = ? "
                "ORDER BY saved_at DESC",
                (client_id,),
            ).fetchall()
        ]

        rev = client_revenue_summary(conn, client_id)

        return jsonify({
            "client_id":        row["client_id"],
            "name":             row["name"] or "",
            "company":          row["company"] or "",
            "contacts":         _read_contacts(client_id),
            "address":          row["address"] or "",
            "notes":            row["notes"] or "",
            "created_at":       row["created_at"] or "",
            "updated_at":       row["updated_at"] or "",
            "linked_quotes":    linked_quotes,
            "linked_invoices":  linked_invoices,
            "revenue":          rev,
        })


    @app.route("/api/clients/<client_id>", methods=["DELETE"])
    def delete_client(client_id):
        """Delete a client profile. Does NOT delete their quotes or invoices (FK set to NULL)."""
        row = conn.execute("SELECT 1 FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        if not row:
            return jsonify({"error": f"client '{client_id}' not found"}), 404
        conn.execute("DELETE FROM clients WHERE client_id = ?", (client_id,))
        conn.commit()
        return jsonify({"status": "deleted", "client_id": client_id})


    @app.route("/api/clients/<client_id>/link", methods=["POST"])
    def link_doc(client_id):
        """
        Manually link a quote or invoice to a client.
        Body: { "doc_type": "quote", "doc_id": "Q-001" }
        """
        body = request.get_json(silent=True) or {}
        doc_type = body.get("doc_type", "").lower()
        doc_id = body.get("doc_id", "").strip()

        if doc_type not in ("quote", "invoice"):
            return jsonify({"error": "doc_type must be 'quote' or 'invoice'"}), 400
        if not doc_id:
            return jsonify({"error": "doc_id is required"}), 400
        if not conn.execute("SELECT 1 FROM clients WHERE client_id = ?", (client_id,)).fetchone():
            return jsonify({"error": f"client '{client_id}' not found"}), 404

        success, message = link_doc_to_client(conn, client_id, doc_type, doc_id)
        if not success:
            return jsonify({"error": message}), 409
        conn.commit()

        return jsonify({"status": "linked", "client_id": client_id, "doc_type": doc_type, "doc_id": doc_id})


    @app.route("/api/clients/<client_id>/unlink", methods=["POST"])
    def unlink_doc(client_id):
        """
        Manually unlink a quote or invoice from a client.
        Body: { "doc_type": "quote", "doc_id": "Q-001" }
        """
        body = request.get_json(silent=True) or {}
        doc_type = body.get("doc_type", "").lower()
        doc_id = body.get("doc_id", "").strip()

        if doc_type not in ("quote", "invoice"):
            return jsonify({"error": "doc_type must be 'quote' or 'invoice'"}), 400
        if not conn.execute("SELECT 1 FROM clients WHERE client_id = ?", (client_id,)).fetchone():
            return jsonify({"error": f"client '{client_id}' not found"}), 404

        unlink_doc_from_client(conn, client_id, doc_type, doc_id)
        conn.commit()
        return jsonify({"status": "unlinked", "client_id": client_id, "doc_type": doc_type, "doc_id": doc_id})


    @app.route("/api/clients/unlinked", methods=["GET"])
    def list_unlinked():
        """Return all quotes and invoices not yet linked to any client."""
        unlinked_quotes = [
            {
                "quote_id":    q["quote_id"],
                "client":      q["client_name"] or "—",
                "job":         q["client_job"] or "",
                "grand_total": q["grand_total"],
                "saved_at":    q["saved_at"],
            }
            for q in conn.execute(
                "SELECT quote_id, client_name, client_job, grand_total, saved_at "
                "FROM quotes WHERE client_id IS NULL ORDER BY saved_at DESC"
            ).fetchall()
        ]
        unlinked_invoices = [
            {
                "invoice_id":  i["invoice_id"],
                "client":      i["client_name"] or "—",
                "job":         i["client_job"] or "",
                "status":      i["status"],
                "grand_total": i["grand_total"],
                "saved_at":    i["saved_at"],
            }
            for i in conn.execute(
                "SELECT invoice_id, client_name, client_job, status, grand_total, saved_at "
                "FROM invoices WHERE client_id IS NULL ORDER BY saved_at DESC"
            ).fetchall()
        ]
        return jsonify({
            "unlinked_quotes":   unlinked_quotes,
            "unlinked_invoices": unlinked_invoices,
        })


    @app.route("/api/clients/search", methods=["GET"])
    def search_clients():
        """Quick-search clients by name or company for autocomplete. ?q=acme"""
        query = request.args.get("q", "").lower().strip()
        rows = conn.execute("SELECT * FROM clients ORDER BY company, name").fetchall()

        results = []
        for row in rows:
            name = (row["name"] or "").lower()
            company = (row["company"] or "").lower()
            if not query or query in name or query in company:
                results.append({
                    "client_id": row["client_id"],
                    "name":      row["name"] or "",
                    "company":   row["company"] or "",
                    "address":   row["address"] or "",
                    "contacts":  _read_contacts(row["client_id"]),
                })
        results.sort(key=lambda x: (x.get("company") or x.get("name", "")).lower())
        return jsonify({"clients": results[:20]})
