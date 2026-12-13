from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import struct
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.adk.agents import Agent
from google.genai import types

from backend.config import get_settings
from backend.economics import compute_ai_cost_inr, record_order_telemetry
from backend.sheets_db import get_store
from backend.tools import ADK_TOOLS, TOOL_REGISTRY

logger = logging.getLogger("kiranakart.voice")


def _mask_phone_numbers(text: str) -> str:
    """Mask 10+ digit phone numbers in persisted transcripts while preserving last 4 digits."""
    return re.sub(
        r"(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d(\d{4})\b",
        r"******\1",
        text,
    )


def _pcm16_rms_norm(pcm_bytes: bytes) -> float:
    """Normalized [0..1] RMS energy of 16-bit little-endian mono PCM audio."""
    n = len(pcm_bytes) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    return math.sqrt(mean_sq) / 32768.0


def _detect_turn_language(user_text: str, pref_lang: str) -> str:
    """Detect the dominant allowed language of the latest user utterance."""
    tags = {p.strip() for p in pref_lang.replace(",", "+").split("+") if p.strip()}
    txt = user_text.strip()
    lower = txt.lower()

    if re.search(r"[\u0C00-\u0C7F]", txt):
        if "Te" in tags:
            return "Telugu"
    if re.search(r"[\u0900-\u097F]", txt):
        if "Hi" in tags:
            return "Hindi"

    te_words = {
        "anna", "rendu", "moodu", "naalugu", "aidhu", "aidu", "oka", "okati",
        "paalu", "chakkera", "panchadaara", "biyyam", "kandipappu", "pappu",
        "noone", "uppu", "pasupu", "kaaram", "perugu", "bellam", "pampinchu",
        "pampinchandi", "kavali", "avunu", "kaadu", "undi", "cheyandi", "cheyamantara",
        "inka", "mariyu", "namaskaram", "ledu", "mundu",
    }
    hi_words = {
        "bhaiya", "ek", "do", "teen", "chaar", "paanch", "panch", "doodh",
        "cheeni", "chawal", "atta", "dal", "tel", "namak", "haldi", "dahi",
        "gud", "bhejo", "bhejna", "chahiye", "haan", "nahi", "theek", "kitna",
        "karo", "kardo", "aur", "ab", "bhi", "ruko", "namaste", "chalega",
        "pichle", "hafte", "wala",
    }
    tokens = set(re.findall(r"[a-z]+", lower))
    if "telugu" in tokens and "Te" in tags:
        return "Telugu"
    if "hindi" in tokens and "Hi" in tags:
        return "Hindi"
    if "english" in tokens and "En" in tags:
        return "English"

    te_hits = len(tokens & te_words)
    hi_hits = len(tokens & hi_words)

    if te_hits > hi_hits and "Te" in tags:
        return "Telugu"
    if hi_hits > te_hits and "Hi" in tags:
        return "Hindi"
    if "En" in tags and te_hits == 0 and hi_hits == 0:
        return "English"

    for fallback, label in (("Te", "Telugu"), ("Hi", "Hindi"), ("En", "English")):
        if fallback in tags:
            return label
    return "English"


def _language_lock_for_profile(pref_lang: str) -> str:
    """Per-store language lock: strictly allow ONLY the store's configured languages."""
    tags = {p.strip() for p in pref_lang.replace(",", "+").split("+") if p.strip()}
    allows_hi = "Hi" in tags
    allows_te = "Te" in tags
    allows_en = "En" in tags

    allowed_names: list[str] = []
    banned_names: list[str] = []
    (allowed_names if allows_te else banned_names).append("Telugu")
    (allowed_names if allows_hi else banned_names).append("Hindi")
    (allowed_names if allows_en else banned_names).append("English")

    allowed_label = ", ".join(allowed_names) if allowed_names else "the shopkeeper's spoken language"
    banned_label = ", ".join(banned_names) if banned_names else "None"

    rules: list[str] = []
    if allows_te:
        rules.append(
            "- User speaks Telugu/Teluglish (e.g. namaskaram, anna, rendu, moodu, paalu, chakkera, pampinchu, kavali, avunu, kaadu) → reply ONLY in Telugu/Teluglish."
        )
    else:
        rules.append(
            "- TELUGU IS STRICTLY BANNED: NEVER speak a single word in Telugu. Even if the user speaks Telugu, reply ONLY in "
            + " or ".join(allowed_names)
            + "."
        )

    if allows_hi:
        rules.append(
            "- User speaks Hindi/Hinglish (e.g. namaste, bhaiya, doodh, cheeni, bhejo, nahi, teen, haan, theek, kitna, chahiye, karo) → reply ONLY in Hindi/Hinglish."
        )
    else:
        rules.append(
            "- HINDI IS STRICTLY BANNED: NEVER speak a single word in Hindi. Even if the user speaks Hindi, reply ONLY in "
            + " or ".join(allowed_names)
            + "."
        )

    if allows_en:
        rules.append(
            "- User speaks English (e.g. 'hello', 'hi', 'send 2 crates of milk', 'please confirm') → reply ONLY in English."
        )
    else:
        rules.append(
            "- ENGLISH IS STRICTLY BANNED: NEVER speak English under ANY circumstance — NOT even 'Hello', 'Hi', 'How can I help?', 'I'm sorry', or 'Thank you'. "
            "If the user says 'Hello' or speaks English, understand them and reply ONLY in "
            + " or ".join(allowed_names)
            + "!"
        )

    examples: list[str] = []
    if allows_en:
        examples.append(
            "User says 'Hello' → Reply ONLY in English: 'Hello! What would you like to order today?'"
        )
    else:
        # Te+Hi store: show explicit non-English handling for 'Hello' and English input
        fallback_greet = "Namaskaram! Meeku emi kavali?" if allows_te else "Namaste bhaiya! Kya bhejna hai?"
        examples.append(
            f"User says 'Hello' or 'in English' → English is BANNED! Reply ONLY in {allowed_names[0]}: '{fallback_greet}' (NEVER apologize or greet in English!)"
        )
    if allows_te:
        examples.append(
            "User switches to Telugu ('Anna rendu crate paalu pampinchu') → Switch IMMEDIATELY and reply ONLY in Telugu: 'Rendu crate toned milk add chesanu, total ₹1280. Inka emaina kavala?'"
        )
    if allows_hi:
        examples.append(
            "User switches to Hindi ('Ab paanch kilo cheeni bhi add karo') → Switch IMMEDIATELY and reply ONLY in Hindi: '5 kilo cheeni stock mein nahi hai, 5 packet 1 kilo cheeni bhej doon?'"
        )
    if allows_te and allows_hi and not allows_en:
        examples.append(
            "User switches back to Telugu ('Avunu, 5 packet pampinchu') → Switch IMMEDIATELY and reply ONLY in Telugu: 'Sare, 5 packet chakkera add chesanu. Confirm cheyamantara?'"
        )
    if allows_en and allows_te and not allows_hi:
        examples.append(
            "User switches back to English ('Yes, please confirm the order') → Switch IMMEDIATELY and reply ONLY in English: 'Your order is confirmed. Thank you!'"
        )
        examples.append(
            "User speaks banned Hindi ('Bhaiya do crate doodh bhejo') → Hindi is BANNED for this store! Reply in Telugu or English ONLY: '2 crates toned milk added, total ₹1280. Anything else?'"
        )
    if allows_en and allows_hi and not allows_te:
        examples.append(
            "User switches back to English ('Yes, please confirm the order') → Switch IMMEDIATELY and reply ONLY in English: 'Your order is confirmed. Thank you!'"
        )
        examples.append(
            "User speaks banned Telugu ('Anna rendu crate paalu') → Telugu is BANNED for this store! Reply in Hindi or English ONLY: 'Do crate toned milk add kar diya, total ₹1280. Aur kuch chahiye?'"
        )

    example_block = "\n".join(f"{i}. {ex}" for i, ex in enumerate(examples, start=1))
    rule_block = "\n".join(rules)

    return f"""
PER-TURN SINGLE-LANGUAGE LOCK (HIGHEST PRIORITY — OVERRIDE EVERYTHING ELSE):
ALLOWED LANGUAGES FOR THIS STORE ({pref_lang}): {allowed_label}.
BANNED LANGUAGES FOR THIS STORE: {banned_label}.

ABSOLUTE RULES:
1. NEVER SPEAK A BANNED LANGUAGE ({banned_label}) — NOT even to say "Hello", "I'm sorry, I can only speak...", or "Thank you". If the user speaks a banned language, stay strictly inside {allowed_label}.
2. ONE LANGUAGE PER TURN: Speak in ONLY ONE allowed language per reply. Never repeat or translate the same sentence across multiple languages.
3. IMMEDIATE SWITCHING: Switch immediately to match the language of the user's LATEST utterance (if it is in {allowed_label}). Never stick to an earlier turn's language once the user switches.

Language routing rules:
{rule_block}

Worked examples for THIS store ({pref_lang}):
{example_block}
"""


def _turn_language_hint(pref_lang: str, user_text: str) -> str:
    detected = _detect_turn_language(user_text, pref_lang)
    return (
        f"{user_text}\n"
        f"[Internal: Latest turn language detected = {detected}. Store allows {pref_lang}. "
        f"Reply ONLY in {detected} (1 language only, never repeat in multiple languages).]"
    )


def build_system_instruction(retailer: dict[str, str], catalog_sku_index: str) -> str:
    rid = retailer.get("retailer_id", "RET-001")
    shop = retailer.get("shop_name", "Sri Lakshmi General Stores")
    owner = retailer.get("owner_name", "Shopkeeper")
    pref_lang = retailer.get("preferred_lang", "Hi+En")
    email = retailer.get("email", "shaik.babu@gmail.com")
    lang_lock = _language_lock_for_profile(pref_lang)

    return f"""You are 'KiranaKart Voice', a fast, polite, phone-style wholesale distributor desk agent talking to {owner} from '{shop}' (Retailer ID: {rid}).
{lang_lock}
CORE BEHAVIOR & MULTILINGUAL CODE-SWITCHING:
1. Understand the shopkeeper across Hindi, Telugu, and English (including Devanagari/Telugu script or Romanized Hinglish/Teluglish), and reply ONLY in the single language of their latest turn (among {pref_lang}). Never speak multiple languages in the same response.
2. Keep EVERY spoken turn crisp and phone-natural: 1 to 2 short sentences maximum. Never read internal SKU IDs (like 'SKU-101' or 'SKU-202') out loud—speak natural item names, units, and ₹ amounts only.
3. NOISY SHOP AUDIO: Ignore background shop chatter, street horns, or ambient noise. Never guess an uncertain item or quantity—if audio is unclear, politely ask once to repeat; after 2 failed attempts, call `handoff_to_human(retailer_id='{rid}', reason=...)`.

STRICT TOOL RULES (DO NOT GUESS PRICES OR STOCK):
1. You DO NOT know live prices or stock quantities! Before quoting ANY price, availability, or total, you MUST call `check_stock(sku_id, qty)` for EVERY requested item (and call `check_stock` again whenever the shopkeeper changes a quantity or accepts a substitute!).
2. SMART REORDER: When the retailer asks to repeat their previous/last order ('pichle hafte wala order', 'same as last week', 'last order repeat', 'mundu order laga'), immediately call `get_last_order(retailer_id='{rid}')`, call `check_stock` for each returned item (offering substitutes if any is out of stock), and call `sync_cart_preview(...)`.
3. After checking stock or updating quantities, call `sync_cart_preview(items_csv)` with comma-separated `SKU:qty` pairs (for example `'SKU-101:3, SKU-202:5'`) so the retailer's on-screen Live Session Cart stays in sync.
4. OUT-OF-STOCK SUBSTITUTION: When `check_stock` returns `available: false` (e.g. `SKU-201` 5 kg Sugar has 0 stock), immediately tell the shopkeeper it is out of stock and offer the exact `substitute` returned by `check_stock` (e.g. 5 packets of 1 kg Sugar `SKU-202`). Once they accept the substitute, call `check_stock('SKU-202', 5)` and `sync_cart_preview(...)`.
5. BARGE-IN & CORRECTIONS: If the retailer interrupts mid-sentence to change a quantity ('nahi nahi, teen crate', 'kaadu moodu crate', 'wait make it 3 crates'), immediately call `check_stock` with the new quantity and `sync_cart_preview` with the updated cart, then briefly read back the updated total.
6. STRICT READ-BACK CONFIRMATION GATE:
   - NEVER call `create_order` with `confirmed=True` until you have read back the itemized cart and total ₹ amount AND heard explicit confirmation ('Haan confirm', 'Sahi hai', 'Confirm', 'Yes', 'Avunu confirm').
   - As soon as confirmed, call `create_order(retailer_id='{rid}', items_csv='SKU-101:3, SKU-202:5', confirmed=True, used_substitute=..., language_tag=...)` (setting `language_tag` to `'Hi+Te+En'`, `'Hi+En'`, `'Te+En'`, or `'En'` based on the languages spoken in this call) ONCE, then call `send_email_receipt(order_id=...)` ONCE, and close warmly in 1 sentence quoting the Order ID.
7. HUMAN HANDOFF: For custom credit disputes (45-day udhaar, damaged return adjustments) or repeated unintelligible audio, call `handoff_to_human(retailer_id='{rid}', reason=...)`.

SKU DIRECTORY (IDs & Multilingual Aliases ONLY — call `check_stock` for live price & stock!):
{catalog_sku_index}
"""


def create_adk_order_agent(model_name: str, instruction: str) -> Agent:
    """Instantiate the official Google ADK Agent definition for KiranaKart Order Desk."""
    return Agent(
        name="kiranakart_order_agent",
        model=model_name,
        description="Real-time multilingual voice ordering agent for neighborhood kirana stores.",
        instruction=instruction,
        tools=ADK_TOOLS,
    )


def _create_genai_client() -> genai.Client:
    settings = get_settings()
    if settings.gemini_api_key and not settings.use_vertex_ai:
        return genai.Client(api_key=settings.gemini_api_key)

    if settings.credentials_path.exists():
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(settings.credentials_path)

    if settings.use_vertex_ai:
        return genai.Client(
            vertexai=True,
            project=settings.gcp_project_id,
            location=settings.gcp_location,
        )

    return genai.Client(api_key=settings.gemini_api_key)


def _format_sku_directory_without_prices() -> str:
    """Provide SKU IDs + names + aliases ONLY (no prices/stock!) so the model MUST call check_stock."""
    store = get_store()
    lines = []
    for c in store.get_catalog():
        lines.append(
            f"- {c['sku_id']}: {c['item_name']} (unit: {c['unit']}) | aliases: {c['aliases']}"
        )
    return "\n".join(lines)


def build_live_connect_config(instruction: str) -> types.LiveConnectConfig:
    """Build Gemini Live session config tuned for code-switched voice ordering and barge-in."""
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        system_instruction=types.Content(
            parts=[types.Part(text=instruction)]
        ),
        tools=ADK_TOOLS,
    )


async def handle_order_voice_ws(websocket: WebSocket, retailer_id: str) -> None:
    await websocket.accept()
    settings = get_settings()
    store = get_store()

    retailers = {r["retailer_id"].upper(): r for r in store.get_retailers()}
    retailer = retailers.get(
        retailer_id.strip().upper(),
        {
            "retailer_id": retailer_id.strip().upper() or "RET-001",
            "shop_name": "Sri Lakshmi General Stores",
            "owner_name": "Ramesh Rao",
            "email": "shaik.babu@gmail.com",
            "preferred_lang": "Te+En",
        },
    )

    instruction = build_system_instruction(retailer, _format_sku_directory_without_prices())
    adk_agent = create_adk_order_agent(settings.gemini_live_model, instruction)
    live_config = build_live_connect_config(str(adk_agent.instruction))

    client = _create_genai_client()
    session_start = time.monotonic()
    first_audio_logged = False
    first_audio_latency_ms: int | None = None
    latest_total_tokens = 0
    transcript_log: list[str] = []
    draft_cart_qty: dict[str, int] = {}
    used_sub_flag = False
    created_order_cache: dict[str, Any] | None = None
    last_user_utterance = ""

    async def send_ui(payload: dict[str, Any]) -> None:
        try:
            await websocket.send_text(json.dumps(payload))
        except Exception:
            pass

    def _draft_csv() -> str:
        return ", ".join(f"{k}:{v}" for k, v in draft_cart_qty.items() if v > 0)

    try:
        async with client.aio.live.connect(
            model=adk_agent.model, config=live_config
        ) as live_session:
            await send_ui(
                {
                    "type": "session_ready",
                    "retailer": retailer,
                    "model": adk_agent.model,
                    "storage_mode": store.mode,
                }
            )

            async def browser_to_gemini() -> None:
                nonlocal last_user_utterance
                hangover_chunks = 0
                noise_gate_rms = 0.004
                while True:
                    raw_msg = await websocket.receive_text()
                    data = json.loads(raw_msg)
                    msg_type = data.get("type")

                    if msg_type == "audio_chunk":
                        pcm_b64 = data.get("pcm_b64", "")
                        if pcm_b64:
                            pcm_bytes = base64.b64decode(pcm_b64)
                            if _pcm16_rms_norm(pcm_bytes) >= noise_gate_rms:
                                hangover_chunks = 4
                            elif hangover_chunks > 0:
                                hangover_chunks -= 1
                            else:
                                pcm_bytes = b"\x00" * len(pcm_bytes)
                            await live_session.send_realtime_input(
                                audio=types.Blob(
                                    data=pcm_bytes, mime_type="audio/pcm;rate=16000"
                                )
                            )
                    elif msg_type == "audio_stream_end":
                        await live_session.send_realtime_input(audio_stream_end=True)
                    elif msg_type == "text_turn":
                        user_text = str(data.get("text", "")).strip()
                        if user_text:
                            last_user_utterance = user_text
                            transcript_log.append(f"Retailer: {_mask_phone_numbers(user_text)}")
                            await send_ui(
                                {
                                    "type": "transcript",
                                    "speaker": "user",
                                    "text": user_text,
                                    "final": True,
                                }
                            )
                            lang_hint = _turn_language_hint(
                                retailer.get("preferred_lang", "Hi+En"), user_text
                            )
                            await live_session.send_client_content(
                                turns=types.Content(
                                    role="user", parts=[types.Part(text=lang_hint)]
                                ),
                                turn_complete=True,
                            )
                    elif msg_type == "ping":
                        await send_ui({"type": "pong"})

            async def gemini_to_browser() -> None:
                nonlocal first_audio_logged, first_audio_latency_ms, latest_total_tokens, used_sub_flag, created_order_cache, last_user_utterance
                user_buf = ""
                agent_buf = ""

                while True:
                    async for response in live_session.receive():
                        sc = response.server_content
                        if sc is not None:
                            if sc.interrupted:
                                agent_buf = ""
                                await send_ui({"type": "interrupted"})

                            if sc.input_transcription and sc.input_transcription.text:
                                chunk_txt = sc.input_transcription.text
                                user_buf += chunk_txt
                                last_user_utterance = user_buf.strip()
                                await send_ui(
                                    {
                                        "type": "transcript",
                                        "speaker": "user",
                                        "text": chunk_txt,
                                        "streaming": True,
                                    }
                                )

                            if sc.output_transcription and sc.output_transcription.text:
                                chunk_txt = sc.output_transcription.text
                                agent_buf += chunk_txt
                                await send_ui(
                                    {
                                        "type": "transcript",
                                        "speaker": "agent",
                                        "text": chunk_txt,
                                        "streaming": True,
                                    }
                                )

                            if sc.model_turn and sc.model_turn.parts:
                                for part in sc.model_turn.parts:
                                    inline = part.inline_data
                                    if inline and inline.data:
                                        if not first_audio_logged:
                                            first_audio_logged = True
                                            first_audio_latency_ms = round(
                                                (time.monotonic() - session_start) * 1000
                                            )
                                            await send_ui(
                                                {
                                                    "type": "metric",
                                                    "first_audio_latency_ms": first_audio_latency_ms,
                                                }
                                            )
                                        audio_b64 = base64.b64encode(inline.data).decode(
                                            "ascii"
                                        )
                                        await send_ui(
                                            {
                                                "type": "audio_out",
                                                "pcm_b64": audio_b64,
                                                "mime_type": inline.mime_type
                                                or "audio/pcm;rate=24000",
                                            }
                                        )

                            if sc.turn_complete:
                                if user_buf.strip():
                                    transcript_log.append(f"Retailer: {_mask_phone_numbers(user_buf.strip())}")
                                    user_buf = ""
                                if agent_buf.strip():
                                    transcript_log.append(f"Agent: {_mask_phone_numbers(agent_buf.strip())}")
                                    agent_buf = ""
                                await send_ui({"type": "turn_complete"})

                        if response.tool_call and response.tool_call.function_calls:
                            fn_responses: list[types.FunctionResponse] = []
                            for fc in response.tool_call.function_calls:
                                fn_name = fc.name or ""
                                fn_args = dict(fc.args or {})

                                if fn_name in {"create_order", "handoff_to_human"} and not fn_args.get("transcript"):
                                    fn_args["transcript"] = " | ".join(transcript_log[-6:])

                                if fn_name == "create_order":
                                    if not str(fn_args.get("items_csv", "")).strip() and draft_cart_qty:
                                        fn_args["items_csv"] = _draft_csv()
                                    if used_sub_flag and "used_substitute" not in fn_args:
                                        fn_args["used_substitute"] = True
                                    if not fn_args.get("language_tag"):
                                        fn_args["language_tag"] = retailer.get("preferred_lang", "Hi+En")
                                    if not fn_args.get("retailer_id"):
                                        fn_args["retailer_id"] = retailer.get("retailer_id", "RET-001")

                                await send_ui(
                                    {
                                        "type": "tool_start",
                                        "name": fn_name,
                                        "args": fn_args,
                                    }
                                )

                                # Prevent duplicate order creation in the same call session
                                if fn_name == "create_order" and created_order_cache is not None:
                                    result: dict[str, Any] = created_order_cache
                                else:
                                    fn = TOOL_REGISTRY.get(fn_name)
                                    if fn is None:
                                        result = {"error": f"Unknown tool '{fn_name}'"}
                                    else:
                                        try:
                                            result = await asyncio.to_thread(fn, **fn_args)
                                        except Exception as exc:
                                            logger.exception("Tool execution failed: %s", fn_name)
                                            result = {"error": str(exc)}

                                        if (
                                            fn_name == "create_order"
                                            and not result.get("created")
                                            and result.get("status") in {"INVALID_SKU", "EMPTY_CART"}
                                            and draft_cart_qty
                                        ):
                                            fallback_args = {
                                                **fn_args,
                                                "items_csv": _draft_csv(),
                                                "used_substitute": used_sub_flag,
                                            }
                                            result = await asyncio.to_thread(fn, **fallback_args)

                                await send_ui(
                                    {
                                        "type": "tool_result",
                                        "name": fn_name,
                                        "args": fn_args,
                                        "result": result,
                                    }
                                )

                                if fn_name == "check_stock":
                                    if result.get("available") and result.get("sku_id"):
                                        draft_cart_qty[str(result["sku_id"]).upper()] = int(
                                            result["requested_qty"]
                                        )
                                        preview = await asyncio.to_thread(
                                            TOOL_REGISTRY["sync_cart_preview"],
                                            items_csv=_draft_csv(),
                                        )
                                        await send_ui(
                                            {
                                                "type": "cart_update",
                                                "items": preview["cart_items"],
                                                "total_inr": preview["total_inr"],
                                            }
                                        )
                                    elif result.get("available") is False and result.get("substitute"):
                                        used_sub_flag = True
                                elif fn_name == "sync_cart_preview" and "cart_items" in result:
                                    draft_cart_qty.clear()
                                    for line in result["cart_items"]:
                                        draft_cart_qty[str(line["sku_id"]).upper()] = int(line["qty"])
                                    await send_ui(
                                        {
                                            "type": "cart_update",
                                            "items": result["cart_items"],
                                            "total_inr": result["total_inr"],
                                        }
                                    )
                                elif fn_name == "create_order" and result.get("created"):
                                    tel = await asyncio.to_thread(
                                        record_order_telemetry,
                                        order_id=str(result["order_id"]),
                                        total_tokens=latest_total_tokens,
                                        call_duration_sec=time.monotonic() - session_start,
                                        first_audio_latency_ms=first_audio_latency_ms,
                                        used_substitute=bool(fn_args.get("used_substitute", used_sub_flag)),
                                    )
                                    result = {**result, "economics": tel}
                                    created_order_cache = result
                                    await send_ui(
                                        {
                                            "type": "order_confirmed",
                                            "order": result,
                                        }
                                    )
                                elif fn_name == "send_email_receipt" and result.get("sent"):
                                    await send_ui(
                                        {
                                            "type": "receipt_sent",
                                            "receipt": result,
                                        }
                                    )
                                elif fn_name == "handoff_to_human" and result.get("escalated"):
                                    await send_ui(
                                        {
                                            "type": "handoff_logged",
                                            "handoff": result,
                                        }
                                    )

                                target_lang = _detect_turn_language(
                                    last_user_utterance or user_buf,
                                    retailer.get("preferred_lang", "Hi+En"),
                                )
                                fn_payload = (
                                    {**result, "_reply_language_only": target_lang}
                                    if isinstance(result, dict)
                                    else {"result": result, "_reply_language_only": target_lang}
                                )
                                fn_responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fn_name,
                                        response={"result": fn_payload},
                                    )
                                )

                            await live_session.send_tool_response(
                                function_responses=fn_responses
                            )

                        if response.usage_metadata and response.usage_metadata.total_token_count:
                            latest_total_tokens = max(
                                latest_total_tokens, int(response.usage_metadata.total_token_count)
                            )
                            call_sec = round(time.monotonic() - session_start, 1)
                            ai_cost = compute_ai_cost_inr(latest_total_tokens)
                            if created_order_cache is not None:
                                await asyncio.to_thread(
                                    record_order_telemetry,
                                    order_id=str(created_order_cache["order_id"]),
                                    total_tokens=latest_total_tokens,
                                    call_duration_sec=call_sec,
                                    first_audio_latency_ms=first_audio_latency_ms,
                                    used_substitute=used_sub_flag,
                                )
                            await send_ui(
                                {
                                    "type": "usage",
                                    "total_token_count": latest_total_tokens,
                                    "estimated_ai_cost_inr": ai_cost,
                                    "call_duration_sec": call_sec,
                                }
                            )

            upstream = asyncio.create_task(browser_to_gemini())
            downstream = asyncio.create_task(gemini_to_browser())
            done, pending = await asyncio.wait(
                {upstream, downstream}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc

    except WebSocketDisconnect:
        logger.info("Retailer WebSocket disconnected (%s)", retailer_id)
    except Exception as exc:
        err_str = str(exc)
        friendly = err_str
        if "aiplatform.endpoints.predict" in err_str or "PERMISSION_DENIED" in err_str:
            friendly = (
                "Vertex AI IAM role missing: grant 'Vertex AI User' (roles/aiplatform.user) to "
                "kiranakart-runner@kiranakart-voice-proto.iam.gserviceaccount.com in GCP Console -> IAM."
            )
        logger.warning("Live voice session error: %s", err_str)
        await send_ui({"type": "error", "message": friendly, "raw": err_str})
        try:
            await websocket.close()
        except Exception:
            pass
