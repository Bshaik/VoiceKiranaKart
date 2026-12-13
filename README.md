# KiranaKart Voice

**Phone-style, real-time multilingual voice ordering agent for neighborhood kirana stores and FMCG distributors.**  
*Built for Build with Google Gemini (`Customer & Frontline Voice Agents`) — Team KiranaKart (Shaik Babu)*

### Live Prototype & Links
* **Working Prototype (Retailer Voice PWA):** [https://kiranakart-voice-194384294408.us-central1.run.app/order](https://kiranakart-voice-194384294408.us-central1.run.app/order)
* **Distributor Ops Dashboard:** [https://kiranakart-voice-194384294408.us-central1.run.app/dashboard](https://kiranakart-voice-194384294408.us-central1.run.app/dashboard)
* **Live Health Endpoint:** [https://kiranakart-voice-194384294408.us-central1.run.app/api/health](https://kiranakart-voice-194384294408.us-central1.run.app/api/health)
* **Public GitHub Repository:** [https://github.com/Bshaik/VoiceKiranaKart](https://github.com/Bshaik/VoiceKiranaKart)

#### Automated Gmail Receipt Proof (`gmail_smtp`)
Real HTML confirmation email dispatched from `KiranaKart Wholesale Desk` via `send_email_receipt('ORD-1001')`:

![Automated Gmail Order Confirmation Receipt for ORD-1001](docs/proof/gmail_receipt_ord1001.png)

---

## 1. Prototype Brief

### The Problem
Neighborhood kirana retailers reorder daily inventory from wholesale FMCG distributors over hasty phone calls and unstructured WhatsApp voice notes—mixing **Hindi, Telugu, and English** in the same sentence. Distributor staff manually note these calls and re-type them into billing systems, leading to:
* Peak-hour missed calls and delayed after-hours ordering
* Manual transcription errors on SKUs, pack sizes, and quantities
* Delayed stockout communication (discovering an item is unavailable hours later)

### Our Solution
**KiranaKart Voice** answers the retailer in their own language over a low-latency bidirectional audio stream (`gemini-live-2.5-flash-native-audio` on Vertex AI + Google ADK). It understands code-switched Hinglish/Teluglish/English speech even under shop background noise, checks live inventory in Google Sheets, suggests pack-size-aware substitutes for out-of-stock SKUs, handles mid-sentence barge-in corrections, reads back the itemized cart for mandatory spoken confirmation, writes the order atomically, and dispatches an HTML receipt via Gmail.

### Key Features
* **Per-Turn Single-Language Switching:** Responds in **one language per turn** matching the retailer's latest utterance (`Hi+En`, `Te+En`, `Te+Hi`, or `Hi+Te+En`) without repeating greetings across multiple languages.
* **Devanagari, Telugu & Romanized Search:** Normalizes Devanagari (`दूध`, `चीनी`), Telugu (`పాలు`, `చక్కెర`, `కందిపప్పు`), and Romanized Hinglish/Teluglish aliases plus pack-size matching in `search_catalog`.
* **Noisy Shop & Echo-Safe Barge-In:** Browser WebRTC `noiseSuppression: true` + playback-aware dual-threshold `AudioWorklet` echo gate (`0.008` idle / `0.035` during agent playback) + server-side 16 kHz PCM RMS noise gate.
* **Stock-Aware OOS Substitution:** Automatically converts `SKU-201` (5 kg Sugar, 0 stock) into `5 × SKU-202` (1 kg Sugar Packets) via `check_stock`.
* **Code-Enforced Confirmation Gate & Smart Reorder:** `create_order` rejects execution unless `confirmed=True` after verbal read-back; `get_last_order` supports voice-driven repeat orders.
* **Atomic Concurrent Order Locks:** Prevents inventory overselling and `order_id` collisions across simultaneous callers in both `LocalCSVStore` (`RLock` + `fcntl.flock`) and `GoogleSheetsStore` (`RLock` + 15s/8s TTL cache bypass).
* **Unit Economics & Distributor Ops Dashboard (`/dashboard`):** Tracks live Gemini Live token cost (₹), gross wholesale margin, net ops savings vs. manual telesales, and OOS revenue recovered.

### System Architecture

```mermaid
flowchart LR
    PWA["Retailer Voice PWA (/order)<br/>16kHz PCM + Echo Gate"] <-->|WebSocket Audio & Cart Events| GW["FastAPI + ADK Gateway<br/>(Cloud Run · voice_gateway.py)"]
    GW <-->|Bidirectional Native Audio + Tools| GL["Vertex AI Gemini Live<br/>(gemini-live-2.5-flash-native-audio)"]
    GW -->|Atomic Locks & Check/Deduct| DB["Google Sheets DB (KiranaKart_Master_DB)<br/>or LocalCSVStore Fallback"]
    GW -->|HTML Order Receipt| MAIL["Gmail HTTPS Relay / SMTP<br/>(mailer.py)"]
    GW -->|Token Cost & Duration| ECON["Unit Economics Telemetry<br/>(economics.py)"]
    DB --> DASH["Distributor Ops Dashboard (/dashboard)<br/>+ Gemini Enterprise Ops Agent"]
    ECON --> DASH
```

---

## 2. Your Build Journey

1. **Zero-Friction Data & Notification Pivot (Sheets + Gmail + Local Sandbox):**  
   Started with an architecture targeting Firestore and Twilio, then pivoted to **Google Sheets (`KiranaKart_Master_DB`) + Gmail SMTP** with a drop-in **`LocalCSVStore`** mirror (`backend/sheets_db.py`). This preserved full offline/sandbox testability while allowing live judges and staff to inspect real rows appearing in Google Sheets and Gmail inboxes.
2. **Solving Multi-Language Greeting Repetition & Mid-Call Language Inertia:**  
   During live voice testing on a tri-lingual store (`Hi+Te+En`), saying `"Hello"` initially caused the model to greet in Hindi, Telugu, and English all at once, and live audio turns lagged on `TE → HI → EN` switches. We added `_language_lock_for_profile` (explicitly enforcing 1 language per turn + greeting rules) and runtime `_detect_turn_language()` injection inside tool `FunctionResponse` payloads (`voice_gateway.py`), verified via a 4-turn `EN → TE → HI → EN` live audio test.
3. **Hardening Audio for Noisy Shops & Preventing False Barge-Ins:**  
   Live testing against Vertex AI revealed two critical findings:
   * Attaching `RealtimeInputConfig` to `LiveConnectConfig` on `gemini-live-2.5-flash-native-audio` caused the live session to hang silently without emitting audio/transcripts.
   * A fixed low mic gate (`0.004` RMS) let speaker playback bleed back into the mic, triggering false `[BARGE-IN]` flushes.  
   We replaced `RealtimeInputConfig` with a **server-side 16 kHz PCM RMS gate** (`voice_gateway.py`) and upgraded the browser `AudioWorklet` (`pcmStream.ts`) to a **playback-aware dual-threshold gate** (`0.008` idle, `0.035` × 2 chunks while `agentSpeaking` is true) with WebRTC `noiseSuppression: true`. We also added Devanagari/Telugu script normalization and pack-size scoring to `tools.py`.
4. **Eliminating Concurrent Overselling & ID Collisions:**  
   An audit of `create_order` exposed a TOCTOU race condition: `GoogleSheetsStore` cached `Catalogue_Stock` for 15s and `Orders` for 8s, while `deduct_stock` clamped negative values to `0` and generated `ORD-NNNN` from `len(existing_orders)`. We built `create_order_atomic()` and `create_handoff_atomic()` inside `sheets_db.py` to bypass TTL caches under lock, validate fresh stock, and compute monotonic `max + 1` IDs.
5. **Adding Real-Time Unit Economics:**  
   To move beyond GMV vanity metrics, we added wholesale `cost_inr` per SKU (`Catalogue_Stock.csv` + category fallback in `economics.py`), captured `usage_metadata.total_token_count` and call duration in `voice_gateway.py`, and surfaced per-order AI cost vs. human telesales savings and OOS substitute revenue recovery on `/order` and `/dashboard`.
6. **Reliable Receipt Delivery on Cloud Run (Server-Side Dispatch + HTTPS Relay):**  
   Live Cloud Run testing uncovered two production hurdles: (a) in `AUDIO` modality, `gemini-live-2.5-flash-native-audio` frequently spoke the verbal order confirmation immediately after `create_order` without chaining a second tool call to `send_email_receipt`, and (b) while Gmail SMTP (`587`/`465`) worked locally, Cloud Run's serverless egress dropped raw outbound SMTP sockets (`Connection unexpectedly closed`). We moved receipt dispatch into a deterministic server-side hook on `create_order` (`voice_gateway.py` + in-memory `_RECENT_ORDERS` cache) and added an HTTPS (`port 443`) Google Apps Script relay (`GMAIL_WEBHOOK_URL` in `mailer.py`) with automatic SMTP fallback for local runs.

---

## 3. Verified Benchmarks & Test Results

### A. Code-Switched Hindi/Telugu Accuracy Under Noisy Shop Audio (`tests/eval_noisy_audio.py`)
Synthesized 16 kHz mono speech via macOS voices (`Lekha` hi_IN, `Geeta` te_IN, `Rishi` en_IN) mixed with realistic kirana noise (120/240 Hz fridge hum, shop chatter babble, and 440/554 Hz street horn bursts) and streamed live into `gemini-live-2.5-flash-native-audio`:

| Condition / Noise Tier | Cases | Passed | Pass Rate | Notes |
| :--- | :---: | :---: | :---: | :--- |
| **Offline Indic NLU Suite (`--offline`)** | 8 | 8 | **100.0%** | Devanagari, Telugu, Hinglish, Teluglish + pack-size match |
| **Live: Clean Audio** | 2 | 2 | **100.0%** | Multi-SKU Hinglish & Teluglish |
| **Live: +10 dB Shop Noise** (hum + babble) | 4 | 4 | **100.0%** | Hindi, Telugu, OOS sugar substitute, Smart Reorder (`get_last_order`) |
| **Live: +5 dB Street Horn + Babble** | 3 | 1 | **33.3%** | `TC-06` passed; `TC-08` understood Telugu & offered 5×1 kg substitute (passed `qty=5` to `check_stock`); `TC-07` clipped under horn burst |
| **Live: Noise-Only Guardrail** | 1 | 1 | **100.0%** | Zero hallucinated orders or tool calls |
| **Overall Live End-to-End (`--live`)** | **10** | **8** | **80.0%** | Median first-audio latency: **2,630 ms** · Avg tokens/turn: **2,765** |

*(Full per-case report: [`tests/eval_noisy_audio_report.json`](tests/eval_noisy_audio_report.json))*

### B. Concurrent Order Lock Verification (`tests/test_concurrent_orders.py`)
* **`LocalCSVStore` 5-thread race** (45 crates in stock, 5 threads requesting 20 each behind `threading.Barrier`): **2 confirmed** (unique IDs), **3 blocked** (`INSUFFICIENT_STOCK`), **5 crates remaining**.
* **`LocalCSVStore` 10-thread boundary race** (22 buckets in stock, 10 threads requesting 5 each): **4 confirmed** (unique IDs), **6 blocked**, **2 buckets remaining**.
* **`GoogleSheetsStore` stale-cache bypass + 4-thread race** (15s TTL cache warmed at 45, live sheet reduced to 5, 15 ms simulated API latency, 4 threads requesting 3 each): **1 confirmed**, **3 blocked** (`available_stock=2`, `substitute_sku_id=SKU-102`), **2 remaining**.
* **6-thread concurrent handoffs:** 6 strictly unique `HO-NNN` IDs.

### C. Unit Economics (`tests/test_unit_economics.py`, Seeded + Telemetry Baseline)
Model assumptions (`backend/economics.py`): `₹0.25 / 1K` blended Gemini Live tokens + `₹0.15` Cloud Run compute share vs. `₹28.00` manual telesales/billing order baseline.

| Metric | Observed Value |
| :--- | :--- |
| **Average Order Value (AOV)** | **₹2,023.33** |
| **Avg Gross Wholesale Margin** | **₹154.67 / order** (**7.6%** margin) |
| **AI Voice + Compute Cost / Order** | **₹2.33 / order** (**0.12%** of GMV) |
| **Net Ops Savings / Order (vs. ₹28 manual)** | **₹25.67 / order** |
| **100-Shop Scale ROI (15 orders/shop/mo)** | **₹38,505 / month** saved |
| **OOS Substitute Revenue Recovered** | **₹240.00** (`ORD-1002`: 5 × 1 kg Sugar `SKU-202`) |

---

## 4. Setup, Run & Verification

### Prerequisites
* Python 3.12 (`python3 -m venv .venv`) and Node.js 20+
* Copy `.env.example` → `.env`:
  * Vertex AI (`GCP_PROJECT_ID`, `GCP_LOCATION`, `GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_APPLICATION_CREDENTIALS=./credentials.json`) or `GEMINI_API_KEY`
  * Optional live storage/email: `SHEET_ID` (Google Sheets) and `GMAIL_USER` + `GMAIL_APP_PASSWORD` (local Gmail SMTP) or `GMAIL_WEBHOOK_URL` (HTTPS `443` Google Apps Script relay on Cloud Run where outbound SMTP sockets are restricted). Leaving `SHEET_ID` blank runs in instant `LocalCSVStore` mode.

### Install & Build
```bash
.venv/bin/pip install -r backend/requirements.txt
cd frontend && npm ci && npm run build && cd ..
```

### Run Locally
```bash
# Single-command server (serves API, WebSockets, and built frontend/dist on port 8000)
.venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8000
```
* Retailer Voice PWA: `http://localhost:8000/order`
* Distributor Ops Dashboard: `http://localhost:8000/dashboard`

### Run Automated Verification Suites
```bash
# Core ADK tools & Devanagari/Telugu search checks
.venv/bin/python -m tests.verify_phase1_tools

# Multi-threaded concurrency & stale-cache lock tests
.venv/bin/python -m tests.test_concurrent_orders

# Unit economics & /api/dashboard ROI checks
.venv/bin/python -m tests.test_unit_economics

# Noisy code-switched audio evaluation (offline NLU/DSP or live Gemini Live)
.venv/bin/python -m tests.eval_noisy_audio --offline
.venv/bin/python -m tests.eval_noisy_audio --live
```

### Deploy to Cloud Run
```bash
gcloud run deploy kiranakart-voice \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --session-affinity \
  --min-instances 0 \
  --max-instances 1
```
*(Use `--session-affinity` for WebSocket sessions and configure secrets/env vars via Cloud Run Secret Manager / `--set-env-vars` without baking `.env` or `credentials.json` into the image.)*
