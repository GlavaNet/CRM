"""
server.py
─────────
Orchestrator — ties together crm.py, catalog.py, and quote_engine.py.
All business logic lives in the modules; this file only handles
app creation, directory setup, and startup.

Start:
    python server.py
    OLLAMA_MODEL=llama3.1:8b PORT=5001 python server.py

Endpoints registered by module:
    crm.py      → /api/settings, /api/quotes/*, /api/invoices/*, /api/clients/*
    catalog.py  → /api/catalogs/*
    server.py   → /, /api/health, /api/models, /api/session/*
"""

import json
import os
import uuid
from pathlib import Path
from flask import Flask, Response, jsonify, request, send_file, stream_with_context

from env_loader import load_dotenv
load_dotenv()  # must run before any os.environ.get() calls below

from crm     import register_crm_routes
from catalog import register_catalog_routes
from quote_engine import QuoteInterview, quote_json_to_builder, DEFAULT_MODEL
import requests as req

# ─── Config ───────────────────────────────────────────────────────────────────

app = Flask(__name__)
app.json.sort_keys = False

OLLAMA_URL = os.environ.get("OLLAMA_URL",   "http://localhost:11434")
MODEL      = os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)
PORT       = int(os.environ.get("PORT", 5000))

BASE_DIR      = Path(__file__).parent
DATA_DIR      = Path(os.environ.get("CRM_DATA_DIR", BASE_DIR / "data"))
HTML_FILE     = BASE_DIR / "app.html"
SETTINGS_FILE = BASE_DIR / "settings.json"   # legacy; no longer read at runtime,
                                              # kept only for the startup banner below
DB_PATH       = Path(os.environ.get("CRM_DB_PATH", DATA_DIR / "crm.db"))
CATALOGS_DIR  = Path(os.environ.get("CRM_CATALOGS_DIR", DATA_DIR / "catalogs"))

DATA_DIR.mkdir(exist_ok=True)
CATALOGS_DIR.mkdir(parents=True, exist_ok=True)

# scraper_orchestrator reads these same directories via its own env vars
# (CRM_CATALOGS_DIR, CATALOG_STAGING_DIR, SCRAPE_LOG_DIR) so both the
# on-demand Flask routes and a standalone `python scraper_orchestrator.py
# --serve` process agree on where staged/live catalogs and logs live.
# All data (db, catalogs, staged scrapes, scrape logs) lives under one
# gitignored data/ directory by default, rather than scattered loose
# next to the source files.
os.environ.setdefault("CRM_CATALOGS_DIR", str(CATALOGS_DIR))
os.environ.setdefault("CATALOG_STAGING_DIR", str(DATA_DIR / "catalog_staging"))
os.environ.setdefault("SCRAPE_LOG_DIR", str(DATA_DIR / "scrape_logs"))

DEFAULT_SETTINGS = {
    "rates": {
        "standard":     int(os.environ.get("DEFAULT_RATE_STANDARD", 125)),
        "after_hours":  int(os.environ.get("DEFAULT_RATE_AFTER_HOURS", 175)),
        "project_mgmt": int(os.environ.get("DEFAULT_RATE_PROJECT_MGMT", 100)),
    },
    "business": {
        # PII (business name, email, phone, address) lives in .env, not in
        # source — see .env.example at the repo root for the full list of
        # supported keys. These os.environ.get() calls only ever see real
        # values once load_dotenv() (above) has populated them from a
        # local, gitignored .env file; a fresh checkout with no .env falls
        # back to empty/generic values here, and the person fills in their
        # real business info from Settings in the running app instead.
        "name":     os.environ.get("BUSINESS_NAME", "GlavaNet CRM"),
        "tagline":  os.environ.get("BUSINESS_TAGLINE", ""),
        "email":    os.environ.get("BUSINESS_EMAIL", ""),
        "phone":    os.environ.get("BUSINESS_PHONE", ""),
        "location": os.environ.get("BUSINESS_ADDRESS", ""),
    },
}

# Shared in-memory AI session store
sessions: dict[str, QuoteInterview] = {}

# ─── Register module routes ────────────────────────────────────────────────────

register_crm_routes(app, DB_PATH, SETTINGS_FILE, DEFAULT_SETTINGS, sessions)
register_catalog_routes(app, CATALOGS_DIR)

# Imported here rather than at the top of the file: scraper_orchestrator
# reads CRM_CATALOGS_DIR / CATALOG_STAGING_DIR / SCRAPE_LOG_DIR from the
# environment at import time, and those env vars are only set (via the
# setdefault calls above) once we reach this point in server.py's startup.
from scraper_routes import register_scraper_routes
register_scraper_routes(app)

# ─── Static files ─────────────────────────────────────────────────────────────

@app.route("/")
def index():
    if not HTML_FILE.exists():
        return (
            "<h2>app.html not found</h2>"
            f"<p>Expected: <code>{HTML_FILE}</code></p>",
            404,
        )
    return send_file(HTML_FILE)


# ─── Health / model discovery ─────────────────────────────────────────────────

@app.route("/api/health")
def health():
    try:
        resp = req.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        resp.raise_for_status()
        models = [m["name"] for m in resp.json().get("models", [])]
        model_available = any(MODEL in m for m in models)
        return jsonify({
            "status":           "ok",
            "ollama_url":       OLLAMA_URL,
            "configured_model": MODEL,
            "model_available":  model_available,
            "available_models": models,
        })
    except Exception as e:
        return jsonify({"status": "error", "detail": str(e)}), 503


@app.route("/api/models")
def list_models():
    try:
        resp = req.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        resp.raise_for_status()
        models = [m["name"] for m in resp.json().get("models", [])]
        return jsonify({"models": models, "current": MODEL})
    except Exception as e:
        return jsonify({"error": str(e)}), 503


# ─── Session management (AI intake) ───────────────────────────────────────────

@app.route("/api/session/start", methods=["POST"])
def start_session():
    body        = request.get_json(silent=True) or {}
    description = (body.get("description") or "").strip()
    if not description:
        return jsonify({"error": "description is required"}), 400

    model      = body.get("model") or MODEL
    session_id = str(uuid.uuid4())
    session    = QuoteInterview(model=model)
    sessions[session_id] = session

    try:
        question = session.start(description)
    except Exception as e:
        return jsonify({"error": f"Ollama error: {e}"}), 502

    return jsonify({
        "session_id":      session_id,
        "question":        question,
        "question_number": session.question_count,
        "complete":        session.complete,
    })


@app.route("/api/session/respond", methods=["POST"])
def respond_to_session():
    body       = request.get_json(silent=True) or {}
    session_id = body.get("session_id")
    answer     = (body.get("answer") or "").strip()

    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "session not found — call /api/session/start first"}), 404
    if not answer:
        return jsonify({"error": "answer is required"}), 400
    if session.complete:
        return jsonify({"question": None, "complete": True,
                        "message": "Interview complete. Call /api/session/quote."})

    try:
        question = session.respond(answer)
    except Exception as e:
        return jsonify({"error": f"Ollama error: {e}"}), 502

    return jsonify({
        "question":        question,
        "question_number": session.question_count,
        "complete":        session.complete,
    })


@app.route("/api/session/quote", methods=["POST"])
def generate_quote():
    body       = request.get_json(silent=True) or {}
    session_id = body.get("session_id")

    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "session not found"}), 404
    if not session.complete:
        return jsonify({"error": "interview not complete yet"}), 400

    def generate():
        accumulated = []
        try:
            for chunk in session.generate_quote(stream=True):
                accumulated.append(chunk)
                yield f"event: token\ndata: {json.dumps(chunk)}\n\n"
            raw_json = "".join(accumulated)
            try:
                quote = quote_json_to_builder(raw_json)
                quote["transcript"] = session.get_transcript()
                yield f"event: done\ndata: {json.dumps(quote)}\n\n"
            except ValueError as e:
                yield f"event: error\ndata: {json.dumps(str(e))}\n\n"
        except Exception as e:
            yield f"event: error\ndata: {json.dumps(str(e))}\n\n"

    return Response(
        stream_with_context(generate()),
        content_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/session/transcript", methods=["GET"])
def get_transcript():
    session_id = request.args.get("session_id")
    session    = sessions.get(session_id)
    if not session:
        return jsonify({"error": "session not found"}), 404
    return jsonify({"transcript": session.get_transcript(),
                    "session":    session.export_session()})


@app.route("/api/session/list", methods=["GET"])
def list_sessions():
    return jsonify({
        sid: {"model": s.model, "question_count": s.question_count, "complete": s.complete}
        for sid, s in sessions.items()
    })


# ─── Run ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from crm import merge_settings, DB
    try:
        row = DB.execute("SELECT rates_json, business_json FROM settings WHERE id = 1").fetchone()
        saved = {
            "rates":    json.loads(row["rates_json"]) if row else {},
            "business": json.loads(row["business_json"]) if row else {},
        }
        biz_name = merge_settings(saved, DEFAULT_SETTINGS).get("business", {}).get("name", "GlavaNet CRM")
    except Exception:
        biz_name = DEFAULT_SETTINGS["business"]["name"]

    catalog_count = len(list(CATALOGS_DIR.glob("*.json")))

    print(f"""
╔════════════════════════════════════════════════════╗
║   UniFi Quote Builder — Server                    ║
╠════════════════════════════════════════════════════╣
║  Quote builder:  http://localhost:{PORT}              ║
║  Business:       {biz_name:<33} ║
║  Ollama:         {OLLAMA_URL:<33} ║
║  Model:          {MODEL:<33} ║
║  Catalogs:       {catalog_count} loaded                            ║
║  Database:       {str(DB_PATH):<33} ║
╚════════════════════════════════════════════════════╝

Env overrides:
  OLLAMA_MODEL=llama3.1:8b python server.py
  PORT=5001 python server.py
  CRM_DATA_DIR=/path/to/data python server.py
  CRM_DB_PATH=/path/to/crm.db python server.py
""")
    app.run(host="0.0.0.0", port=PORT, debug=False)
