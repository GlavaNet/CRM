"""
quote_engine.py
───────────────
AI-driven network architecture discovery engine.

Phase 1: Conducts a structured interview as a seasoned Network Architect,
         generating adaptive follow-up questions based on prior answers.

Phase 2: Analyzes the full interview transcript and generates a structured
         quote mapped to the UniFi product catalog.

Talks to a locally-running Ollama instance (default: http://localhost:11434).
Model is configurable — llama3, mistral, qwen2.5, etc.
"""

import json
import re
import requests
from typing import Generator

# ─── Configuration ────────────────────────────────────────────────────────────

OLLAMA_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "llama3"          # swap to any model you have pulled locally
STREAM_CHUNK_SIZE = 1024

# ─── UniFi Catalog (mirrors the quote builder's embedded catalog) ─────────────
# The LLM is given this catalog so it can reason about product selection.
# Keep this in sync with ubiquiti-quote-builder.html.

CATALOG = [
    # Security Gateways
    {"sku": "UDM-Pro",       "name": "UniFi Dream Machine Pro",       "cat": "Security Gateways",  "price": 599,  "desc": "10G gateway, 100+ devices, 3.5 Gbps IPS, 1× NVR bay"},
    {"sku": "UDM-SE",        "name": "UniFi Dream Machine SE",        "cat": "Security Gateways",  "price": 499,  "desc": "10G gateway, built-in 8-port PoE switch, 128 GB NVR SSD"},
    {"sku": "UDM-Pro-Max",   "name": "UniFi Dream Machine Pro Max",   "cat": "Security Gateways",  "price": 799,  "desc": "10G gateway, 200+ devices, 5 Gbps IPS, 2× NVR bays"},
    {"sku": "UCG-Max",       "name": "UniFi Cloud Gateway Max",       "cat": "Security Gateways",  "price": 199,  "desc": "Desktop gateway, 2.5G WAN, 512 GB storage, 200+ devices"},
    # Switches
    {"sku": "USW-Pro-Max-24-POE", "name": "UniFi Switch Pro Max 24 PoE", "cat": "Switches", "price": 799,  "desc": "24-port 2.5G L3, PoE++, 400 W budget, 4× 10G SFP+"},
    {"sku": "USW-Pro-Max-48-POE", "name": "UniFi Switch Pro Max 48 PoE", "cat": "Switches", "price": 1099, "desc": "48-port mixed 2.5G/1G L3, PoE++, 600 W, 4× 10G SFP+"},
    {"sku": "USW-Pro-24-POE",     "name": "UniFi Switch Pro 24 PoE",     "cat": "Switches", "price": 599,  "desc": "24-port L3 GbE, PoE++, 400 W, 2× 10G SFP+"},
    {"sku": "USW-Pro-48-POE",     "name": "UniFi Switch Pro 48 PoE",     "cat": "Switches", "price": 899,  "desc": "48-port L3 GbE, PoE++, 600 W, 4× 10G SFP+"},
    {"sku": "USW-24-POE",         "name": "UniFi Switch 24 PoE",         "cat": "Switches", "price": 379,  "desc": "24-port L2 GbE PoE+, 95 W budget, 2× 1G SFP"},
    {"sku": "USW-Lite-16-POE",    "name": "UniFi Switch Lite 16 PoE",    "cat": "Switches", "price": 199,  "desc": "16-port desktop, 8× PoE+, 45 W budget"},
    {"sku": "USW-Enterprise-24-POE", "name": "UniFi Switch Enterprise 24 PoE", "cat": "Switches", "price": 699, "desc": "24-port 2.5G L3, PoE++, 400 W, 4× 10G SFP+, BGP/OSPF"},
    # Access Points
    {"sku": "U7-Pro",       "name": "UniFi AP U7 Pro",        "cat": "Access Points", "price": 189, "desc": "WiFi 7, tri-band, 6-stream, 2.5G uplink, 300+ clients, PoE+"},
    {"sku": "U7-Pro-Max",   "name": "UniFi AP U7 Pro Max",    "cat": "Access Points", "price": 299, "desc": "WiFi 7, tri-band, 8-stream, spectral scan, 500+ clients, PoE+"},
    {"sku": "U7-Pro-Wall",  "name": "UniFi AP U7 Pro Wall",   "cat": "Access Points", "price": 199, "desc": "WiFi 7, in-wall, 6-stream, 2.5G uplink + GbE passthrough"},
    {"sku": "U6-Pro",       "name": "UniFi AP U6 Pro",        "cat": "Access Points", "price": 179, "desc": "WiFi 6, dual-band, 6-stream, 1G uplink, 300+ clients, PoE+"},
    {"sku": "U6-LR",        "name": "UniFi AP U6 Long-Range", "cat": "Access Points", "price": 149, "desc": "WiFi 6, dual-band, extended range, 802.3af PoE"},
    {"sku": "U6-Lite",      "name": "UniFi AP U6 Lite",       "cat": "Access Points", "price": 99,  "desc": "WiFi 6, compact, 2-stream, 802.3af PoE, low density"},
    {"sku": "U6-IW",        "name": "UniFi AP U6 In-Wall",    "cat": "Access Points", "price": 99,  "desc": "WiFi 6, in-wall, GbE passthrough, 802.3af PoE"},
    {"sku": "U6-Enterprise","name": "UniFi AP U6 Enterprise", "cat": "Access Points", "price": 249, "desc": "WiFi 6E, tri-band, 8-stream, 2.5G uplink, 1500+ clients"},
    # Cameras
    {"sku": "UVC-G5-Pro",          "name": "UniFi Camera G5 Pro",         "cat": "Cameras", "price": 279, "desc": "4K varifocal 3.6-9mm, IR 30m, IP66, PoE"},
    {"sku": "UVC-G5-Turret-Ultra", "name": "UniFi Camera G5 Turret Ultra","cat": "Cameras", "price": 199, "desc": "4K wide-angle, color night vision, IP67, PoE"},
    {"sku": "UVC-G4-Bullet",       "name": "UniFi Camera G4 Bullet",      "cat": "Cameras", "price": 79,  "desc": "2K bullet, IP66, IR 50m, 802.3af PoE"},
    {"sku": "UVC-G4-Doorbell-Pro", "name": "UniFi G4 Doorbell Pro",       "cat": "Cameras", "price": 199, "desc": "2K HDR doorbell, two-way audio, smart detection, PoE"},
    # NVR / Storage
    {"sku": "UNVR",      "name": "UniFi NVR",      "cat": "NVR / Storage", "price": 299, "desc": "4-bay rackmount NVR, 6 camera licenses, drives not included"},
    {"sku": "UNVR-Pro",  "name": "UniFi NVR Pro",  "cat": "NVR / Storage", "price": 499, "desc": "7-bay NVR, 15 camera licenses, RAID 5/6, drives not included"},
    # Door Access
    {"sku": "UA-Hub",        "name": "UniFi Access Hub",       "cat": "Door Access", "price": 199, "desc": "Door access controller, manages up to 4 doors, PoE"},
    {"sku": "UA-Reader-Pro", "name": "UniFi Access Reader Pro","cat": "Door Access", "price": 149, "desc": "NFC + BLE reader, 3.5in touchscreen, PIN, PoE"},
    # Cloud Keys (UniFi OS Consoles — hardware controllers)
    {"sku": "UCK-G2",      "name": "UniFi Cloud Key Gen2",      "cat": "Cloud Keys / Hosting", "price": 129, "desc": "Compact UniFi OS Console, PoE or USB-C, no built-in storage, manages network only"},
    {"sku": "UCK-G2-PLUS", "name": "UniFi Cloud Key Gen2 Plus", "cat": "Cloud Keys / Hosting", "price": 239, "desc": "UniFi OS Console with 1TB HDD NVR, PoE or USB-C, battery backup, runs Network + Protect"},
    # Independent Gateways (require external console — Cloud Key, Hosting, or UniFi Network Server)
    {"sku": "UXG-Lite",       "name": "UniFi Gateway Lite",       "cat": "Cloud Keys / Hosting", "price": 129, "desc": "Desktop independent gateway, 1G WAN/LAN, IDS/IPS, requires external console"},
    {"sku": "UXG-Pro",        "name": "UniFi Gateway Pro",        "cat": "Cloud Keys / Hosting", "price": 299, "desc": "Rackmount 1U independent gateway, 10G SFP+ WAN, 5 Gbps IPS, requires external console"},
    {"sku": "UXG-Max",        "name": "UniFi Gateway Max",        "cat": "Cloud Keys / Hosting", "price": 299, "desc": "Desktop independent gateway, 2.5G WAN, 4-port 2.5G LAN, 5 Gbps IPS, requires external console"},
    {"sku": "UXG-Fiber",      "name": "UniFi Gateway Fiber",      "cat": "Cloud Keys / Hosting", "price": 279, "desc": "Desktop 10G independent gateway, SFP+ WAN, 4-port 2.5G switch, 5 Gbps IPS"},
    {"sku": "UXG-Enterprise", "name": "UniFi Gateway Enterprise", "cat": "Cloud Keys / Hosting", "price": 599, "desc": "Rackmount 1U, 25G SFP28 WAN, 10G LAN, 10 Gbps routing, high-throughput enterprise"},
    # Official UniFi Hosting (cloud-based controller — recurring monthly subscription)
    # Billed directly to client by Ubiquiti; quote as pass-through or note separately.
    # Pricing as of 2025: $29/mo (100 devices), $49/mo (300 devices), $99/mo (1,000 devices).
    # Use qty=12 for annual cost estimation; set margin to 0 if passing through at cost.
    {"sku": "UNIFI-HOSTING-100",  "name": "Official UniFi Hosting — 100 devices",    "cat": "Cloud Keys / Hosting", "price": 29,  "desc": "Ubiquiti-managed cloud controller, up to 100 UniFi devices, monthly subscription"},
    {"sku": "UNIFI-HOSTING-300",  "name": "Official UniFi Hosting — 300 devices",    "cat": "Cloud Keys / Hosting", "price": 49,  "desc": "Ubiquiti-managed cloud controller, up to 300 UniFi devices, monthly subscription"},
    {"sku": "UNIFI-HOSTING-1000", "name": "Official UniFi Hosting — 1,000 devices",  "cat": "Cloud Keys / Hosting", "price": 99,  "desc": "Ubiquiti-managed cloud controller, up to 1,000 UniFi devices, monthly subscription"},
    # Accessories / Cable
    {"sku": "USP-PDU-Pro",    "name": "UniFi Smart PDU Pro",          "cat": "Accessories",   "price": 549, "desc": "14-outlet managed PDU, per-outlet monitoring, 1U"},
    {"sku": "UACC-RACK-15U",  "name": "UniFi 15U Wall Rack",          "cat": "Accessories",   "price": 299, "desc": "15U open-frame wall mount rack"},
    {"sku": "CAT6-1000FT",    "name": "Cat6 Cable 1000ft spool",      "cat": "Cable / Patch", "price": 89,  "desc": "Plenum Cat6, 23AWG, 550MHz, CMR/CMP rated"},
    {"sku": "PATCH-PANEL-24", "name": "24-Port Patch Panel",          "cat": "Cable / Patch", "price": 45,  "desc": "1U 24-port 568B keystone patch panel"},
    {"sku": "PATCH-PANEL-48", "name": "48-Port Patch Panel",          "cat": "Cable / Patch", "price": 79,  "desc": "1U 48-port 568B keystone patch panel"},
    {"sku": "SFP-DAC-1M",     "name": "SFP+ DAC 1m",                 "cat": "Accessories",   "price": 19,  "desc": "Direct-attach copper SFP+, 1 meter twinax"},
]

CATALOG_TEXT = "\n".join(
    f"  {p['sku']} | {p['name']} | ${p['price']} | {p['desc']}"
    for p in CATALOG
)

# ─── System Prompts ────────────────────────────────────────────────────────────

INTERVIEWER_SYSTEM = """\
You are a senior Network Architect with 15+ years designing and deploying \
enterprise and SMB networks using Ubiquiti UniFi equipment. \
You are conducting a structured discovery interview with a client to scope \
a network infrastructure project.

Your job is to ask the SINGLE most important follow-up question given the \
conversation so far. You think like a seasoned architect: you ask about \
business drivers, not just specs. You surface hidden requirements \
(growth, redundancy, compliance, existing infrastructure, budget) before \
committing to a design.

Rules:
- Ask exactly ONE question per turn. Never ask multiple questions at once.
- Questions must be specific and build on what the client has already said.
- Prioritize uncovering: site count, physical layout, device counts, \
  existing cabling/switches, PoE requirements, VLAN/segmentation needs, \
  camera/access-control needs, internet speed, budget range, timeline.
- After 8–12 questions you should have enough to generate a quote. \
  When you have sufficient information, respond ONLY with the exact token: \
  INTERVIEW_COMPLETE
- Do not explain your reasoning. Do not add preamble. Just ask the question \
  (or output INTERVIEW_COMPLETE).
"""

QUOTE_SYSTEM = f"""\
You are a senior Network Architect preparing a detailed project quote \
using the UniFi product catalog below.

AVAILABLE PRODUCTS:
{CATALOG_TEXT}

Given a discovery interview transcript, you will generate a JSON quote \
object. Be conservative on quantities — size for current needs plus \
reasonable near-term growth (≤20%). Always include cabling and patch panels \
when structured cabling is needed.

You MUST respond with ONLY a valid JSON object in exactly this schema \
(no markdown fences, no explanation, just the raw JSON):

{{
  "project_summary": "2–3 sentence description of the project scope",
  "assumptions": ["list of key assumptions made"],
  "line_items": [
    {{
      "sku": "SKU from catalog",
      "name": "product name",
      "qty": <integer>,
      "unit_cost": <number>,
      "margin_pct": <number between 20 and 40>,
      "rationale": "one sentence explaining why this item and quantity"
    }}
  ],
  "labor_items": [
    {{
      "task": "task description",
      "type": "hourly | flat",
      "qty": <number>,
      "rate": <number>,
      "rationale": "one sentence"
    }}
  ],
  "risks": ["list of project risks or open questions"],
  "recommended_followup": ["any items client should clarify before final quote"]
}}

Labor rate guidance (hourly): site survey $150, rack/stack $125, \
cabling $110, controller config $135, project management $100, \
after-hours $175. Use flat fees for fixed-scope tasks like site surveys.

Controller selection guidance:
- UCK-G2: budget deployments, network-only, no cameras, <50 devices.
- UCK-G2-PLUS: when client needs Protect (cameras) + local NVR storage.
- UDM-SE / UDM-Pro / UDM-Pro-Max: all-in-one; include when no separate \
  gateway is needed and client wants a single appliance.
- UXG-* (independent gateways): use when client already has or prefers \
  a separate console (Cloud Key or Official Hosting). Pair with UCK-G2-PLUS \
  or UNIFI-HOSTING-* accordingly.
- UNIFI-HOSTING-*: recommend for multi-site MSP scenarios, when client \
  wants zero on-prem hardware, or when remote management is the priority. \
  Use qty=1 and note it is a monthly recurring cost. Pick tier by device count: \
  100-device tier for <80 devices, 300-device tier for 80-250 devices, \
  1000-device tier for 250+ devices. Set margin_pct=0 if passing through \
  at Ubiquiti's list price; set to your markup if reselling."""

# ─── Ollama Client ─────────────────────────────────────────────────────────────

def _ollama_chat(
    messages: list[dict],
    model: str = DEFAULT_MODEL,
    stream: bool = False,
) -> str | Generator[str, None, None]:
    """
    Send a chat request to Ollama.
    Returns a string (non-stream) or a generator of content chunks (stream=True).
    """
    payload = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "options": {
            "temperature": 0.3,   # low temp = consistent, deterministic quotes
            "num_predict": 2048,
        },
    }

    resp = requests.post(OLLAMA_URL, json=payload, stream=stream, timeout=120)
    resp.raise_for_status()

    if not stream:
        data = resp.json()
        return data["message"]["content"].strip()

    # Streaming: yield content chunks as they arrive
    def _gen():
        for line in resp.iter_lines():
            if not line:
                continue
            try:
                chunk = json.loads(line)
                content = chunk.get("message", {}).get("content", "")
                if content:
                    yield content
                if chunk.get("done"):
                    break
            except json.JSONDecodeError:
                continue

    return _gen()


# ─── Interview Engine ──────────────────────────────────────────────────────────

class QuoteInterview:
    """
    Manages a stateful discovery interview session.

    Usage:
        session = QuoteInterview(model="llama3")
        question = session.start("Small office in Redding, CA")
        while not session.complete:
            answer = input(f"Q: {question}\\nA: ")
            question = session.respond(answer)
        quote = session.generate_quote()
    """

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model
        self.history: list[dict] = []   # full conversation history
        self.complete = False
        self.question_count = 0

    def start(self, initial_description: str) -> str:
        """
        Kick off the interview with a free-text project description from the user.
        Returns the first architect question.
        """
        self.history = [
            {"role": "system", "content": INTERVIEWER_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"I need a network infrastructure quote for the following project:\n\n"
                    f"{initial_description}\n\n"
                    f"Please begin your discovery questions."
                ),
            },
        ]
        return self._ask()

    def respond(self, answer: str) -> str | None:
        """
        Submit the user's answer and get the next question.
        Returns None when the interview is complete.
        """
        if self.complete:
            return None

        self.history.append({"role": "user", "content": answer})
        return self._ask()

    def _ask(self) -> str | None:
        response = _ollama_chat(self.history, model=self.model)
        self.history.append({"role": "assistant", "content": response})

        if "INTERVIEW_COMPLETE" in response:
            self.complete = True
            return None

        self.question_count += 1
        return response

    def generate_quote(self, stream: bool = False) -> str | Generator[str, None, None]:
        """
        After the interview is done, synthesize the transcript into a
        structured JSON quote. Returns raw JSON string or a stream generator.
        """
        transcript = self._build_transcript()

        messages = [
            {"role": "system", "content": QUOTE_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"Here is the complete discovery interview transcript. "
                    f"Generate a detailed quote JSON.\n\n"
                    f"TRANSCRIPT:\n{transcript}"
                ),
            },
        ]

        return _ollama_chat(messages, model=self.model, stream=stream)

    def _build_transcript(self) -> str:
        """Format the conversation history as a readable transcript."""
        lines = []
        for msg in self.history:
            role = msg["role"]
            if role == "system":
                continue
            label = "CLIENT" if role == "user" else "ARCHITECT"
            content = msg["content"].replace("INTERVIEW_COMPLETE", "").strip()
            if content:
                lines.append(f"{label}: {content}")
        return "\n\n".join(lines)

    def get_transcript(self) -> str:
        return self._build_transcript()

    def export_session(self) -> dict:
        """Export full session state for persistence or debugging."""
        return {
            "model": self.model,
            "question_count": self.question_count,
            "complete": self.complete,
            "transcript": self._build_transcript(),
            "history": [m for m in self.history if m["role"] != "system"],
        }


# ─── Quote JSON → Quote Builder Format ────────────────────────────────────────

def quote_json_to_builder(raw_json: str) -> dict:
    """
    Parse the LLM's raw JSON output and normalize it into the format
    expected by the quote builder's JavaScript loadQuote() function.

    Returns a dict ready to be JSON-serialized and sent to the frontend.
    Raises ValueError on unparseable output.
    """
    # Strip any accidental markdown fences the model may have added
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw_json.strip(), flags=re.MULTILINE)
    cleaned = re.sub(r"\s*```$", "", cleaned.strip(), flags=re.MULTILINE)

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(f"LLM returned unparseable JSON: {e}\n\nRaw output:\n{raw_json[:500]}")

    # Build a catalog lookup for price verification
    catalog_by_sku = {p["sku"]: p for p in CATALOG}

    # Normalize line items — fill in unit_cost from catalog if LLM omitted/hallucinated
    normalized_items = []
    for item in data.get("line_items", []):
        sku = item.get("sku", "")
        catalog_entry = catalog_by_sku.get(sku, {})
        unit_cost = item.get("unit_cost") or catalog_entry.get("price", 0)
        normalized_items.append({
            "sku":        sku,
            "name":       item.get("name") or catalog_entry.get("name", sku),
            "qty":        max(1, int(item.get("qty", 1))),
            "unit_cost":  float(unit_cost),
            "margin_pct": float(item.get("margin_pct", 25)),
            "rationale":  item.get("rationale", ""),
        })

    normalized_labor = []
    for item in data.get("labor_items", []):
        normalized_labor.append({
            "task":      item.get("task", ""),
            "type":      item.get("type", "hourly"),
            "qty":       float(item.get("qty", 1)),
            "rate":      float(item.get("rate", 125)),
            "rationale": item.get("rationale", ""),
        })

    return {
        "project_summary":       data.get("project_summary", ""),
        "assumptions":           data.get("assumptions", []),
        "line_items":            normalized_items,
        "labor_items":           normalized_labor,
        "risks":                 data.get("risks", []),
        "recommended_followup":  data.get("recommended_followup", []),
    }


# ─── Standalone CLI (for testing without the server) ──────────────────────────

if __name__ == "__main__":
    import sys

    print("=" * 60)
    print("  UniFi Quote Engine — CLI mode")
    print("  Ctrl+C to quit at any time")
    print("=" * 60)

    model = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_MODEL
    print(f"\nUsing model: {model}")

    session = QuoteInterview(model=model)

    print("\nDescribe your project (press Enter twice when done):")
    lines = []
    while True:
        line = input()
        if line == "" and lines and lines[-1] == "":
            break
        lines.append(line)
    description = "\n".join(lines).strip()

    print("\n" + "-" * 60)
    question = session.start(description)

    while question and not session.complete:
        print(f"\nARCHITECT: {question}\n")
        answer = input("YOU: ").strip()
        if not answer:
            continue
        question = session.respond(answer)

    print("\n" + "-" * 60)
    print("Interview complete. Generating quote...\n")

    raw = session.generate_quote()
    try:
        quote = quote_json_to_builder(raw)
        print(json.dumps(quote, indent=2))

        # Save transcript
        with open("session_transcript.txt", "w") as f:
            f.write(session.get_transcript())
        print("\nTranscript saved to session_transcript.txt")

    except ValueError as e:
        print(f"Error parsing quote: {e}")
        print("\nRaw LLM output:")
        print(raw)
