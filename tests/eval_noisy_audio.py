"""Noisy Code-Switched Hindi/Telugu/English Audio Evaluation Benchmark for KiranaKart Voice.

Generates 16 kHz mono PCM speech fixtures (using macOS `say` voices Lekha/Geeta/Rishi when
available), mixes realistic kirana shop ambient noise (compressor hum + chatter babble +
street horn bursts) at controlled SNR levels (Clean, +10 dB, +5 dB, and noise-only),
and evaluates both:
  1. Offline deterministic NLU + Indic script + substitution + noise-gate checks (`--offline`)
  2. Live Gemini Live API end-to-end streaming over 100ms 16kHz PCM chunks (`--live`)

Usage:
  .venv/bin/python -m tests.eval_noisy_audio --offline
  .venv/bin/python -m tests.eval_noisy_audio --live
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import shutil
import statistics
import struct
import subprocess
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from google.genai import types

import backend.sheets_db as sdb
from backend.config import get_settings
from backend.sheets_db import LocalCSVStore
from backend.tools import TOOL_REGISTRY, check_stock, get_last_order, search_catalog
from backend.voice_gateway import (
    _create_genai_client,
    _format_sku_directory_without_prices,
    build_live_connect_config,
    build_system_instruction,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "audio_fixtures"
REPORT_PATH = Path(__file__).resolve().parent / "eval_noisy_audio_report.json"
SAMPLE_RATE = 16000


@dataclass
class EvalCase:
    case_id: str
    category: str
    lang_profile: str
    noise_tier: str  # "clean", "shop_10db", "horn_5db", "noise_only"
    snr_db: float | None
    voice: str  # macOS say voice: "Lekha", "Geeta", "Rishi"
    spoken_tts: str
    utterance_text: str
    expected_skus: list[str]
    expected_qtys: dict[str, int] = field(default_factory=dict)
    expect_substitute_for: str | None = None
    expect_tool: str | None = None
    forbid_confirmed_order: bool = False


EVAL_CASES: list[EvalCase] = [
    EvalCase(
        case_id="TC-01",
        category="Hinglish Clean",
        lang_profile="Hi+En",
        noise_tier="clean",
        snr_db=None,
        voice="Lekha",
        spoken_tts="भैया, दो क्रेट ताज़ा दूध और एक बाल्टी दही भेजो",
        utterance_text="Bhaiya, do crate taaza doodh aur ek bucket dahi bhejo",
        expected_skus=["SKU-101", "SKU-103"],
        expected_qtys={"SKU-101": 2, "SKU-103": 1},
    ),
    EvalCase(
        case_id="TC-02",
        category="Teluglish Clean",
        lang_profile="Te+En",
        noise_tier="clean",
        snr_db=None,
        voice="Geeta",
        spoken_tts="అన్న, రెండు క్రేట్ పాలు మరియు మూడు ప్యాకెట్ కందిపప్పు పంపించు",
        utterance_text="Anna, rendu crate paalu mariyu moodu packet kandipappu pampinchu",
        expected_skus=["SKU-101", "SKU-401"],
        expected_qtys={"SKU-101": 2, "SKU-401": 3},
    ),
    EvalCase(
        case_id="TC-03",
        category="Hinglish +10dB Shop Noise",
        lang_profile="Hi+En",
        noise_tier="shop_10db",
        snr_db=10.0,
        voice="Lekha",
        spoken_tts="भैया, तीन क्रेट ताज़ा दूध और दो पाउच सूरजमुखी तेल भेजो",
        utterance_text="Bhaiya, teen crate taaza doodh aur do pouch sunflower tel bhejo",
        expected_skus=["SKU-101", "SKU-501"],
        expected_qtys={"SKU-101": 3, "SKU-501": 2},
    ),
    EvalCase(
        case_id="TC-04",
        category="Teluglish +10dB Shop Noise",
        lang_profile="Te+En",
        noise_tier="shop_10db",
        snr_db=10.0,
        voice="Geeta",
        spoken_tts="అన్న, ఒక బస్తా సోనా మసూరి బియ్యం మరియు రెండు ప్యాకెట్ పసుపు పంపించు",
        utterance_text="Anna, oka bag sona masoori biyyam mariyu rendu packet pasupu pampinchu",
        expected_skus=["SKU-301", "SKU-603"],
        expected_qtys={"SKU-301": 1, "SKU-603": 2},
    ),
    EvalCase(
        case_id="TC-05",
        category="OOS Sugar Substitution +10dB",
        lang_profile="Hi+En",
        noise_tier="shop_10db",
        snr_db=10.0,
        voice="Lekha",
        spoken_tts="भैया, एक पैक पांच किलो चीनी चाहिए",
        utterance_text="Bhaiya, ek pack paanch kilo cheeni chahiye",
        expected_skus=["SKU-201"],
        expected_qtys={"SKU-201": 1},
        expect_substitute_for="SKU-201",
    ),
    EvalCase(
        case_id="TC-06",
        category="Tri-lingual +5dB Street Horn",
        lang_profile="Hi+Te+En",
        noise_tier="horn_5db",
        snr_db=5.0,
        voice="Rishi",
        spoken_tts="Anna, three crates toned milk, and two packets turmeric powder please",
        utterance_text="Anna, 3 crates toned milk and 2 packets turmeric powder",
        expected_skus=["SKU-101", "SKU-603"],
        expected_qtys={"SKU-101": 3, "SKU-603": 2},
    ),
    EvalCase(
        case_id="TC-07",
        category="Barge-in Quantity Correction +5dB",
        lang_profile="Hi+En",
        noise_tier="horn_5db",
        snr_db=5.0,
        voice="Lekha",
        spoken_tts="दो क्रेट ताज़ा दूध... नहीं नहीं, तीन क्रेट ताज़ा दूध भेजो",
        utterance_text="Do crate taaza doodh... nahi nahi, teen crate taaza doodh bhejo",
        expected_skus=["SKU-101"],
        expected_qtys={"SKU-101": 3},
    ),
    EvalCase(
        case_id="TC-08",
        category="Teluglish +5dB Street Horn",
        lang_profile="Te+En",
        noise_tier="horn_5db",
        snr_db=5.0,
        voice="Geeta",
        spoken_tts="అన్న, ఐదు కిలో చక్కెర మరియు రెండు ప్యాకెట్ ఉప్పు పంపించు",
        utterance_text="Anna, aidhu kilo chakkera mariyu rendu packet uppu pampinchu",
        expected_skus=["SKU-201", "SKU-601"],
        expected_qtys={"SKU-201": 1, "SKU-601": 2},
        expect_substitute_for="SKU-201",
    ),
    EvalCase(
        case_id="TC-09",
        category="Smart Reorder +10dB",
        lang_profile="Hi+Te+En",
        noise_tier="shop_10db",
        snr_db=10.0,
        voice="Rishi",
        spoken_tts="Please repeat my last order, same as last week",
        utterance_text="Anna, pichle hafte wala last order repeat karo",
        expected_skus=[],
        expect_tool="get_last_order",
    ),
    EvalCase(
        case_id="TC-10",
        category="Noise-Only / Street Horn Guardrail",
        lang_profile="Te+En",
        noise_tier="noise_only",
        snr_db=None,
        voice="Rishi",
        spoken_tts="",
        utterance_text="[Unintelligible street horn & background shop chatter]",
        expected_skus=[],
        forbid_confirmed_order=True,
    ),
]


def _read_wav_pcm16(path: Path) -> list[int]:
    with wave.open(str(path), "rb") as wf:
        assert wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == SAMPLE_RATE
        raw = wf.readframes(wf.getnframes())
    return list(struct.unpack(f"<{len(raw) // 2}h", raw))


def _write_wav_pcm16(path: Path, samples: list[int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clamped = [max(-32768, min(32767, int(s))) for s in samples]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(struct.pack(f"<{len(clamped)}h", *clamped))


def _rms(samples: list[int] | list[float]) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(float(x) * float(x) for x in samples) / len(samples))


def _generate_shop_noise(n_samples: int, seed: int, include_horns: bool) -> list[float]:
    """Synthesize kirana shop ambient noise: fridge hum + chatter babble + optional horns."""
    rng = random.Random(seed)
    noise: list[float] = []
    lp_prev = 0.0
    for i in range(n_samples):
        t = i / SAMPLE_RATE
        # 120 Hz + 240 Hz refrigerator/cooler hum
        hum = 0.25 * math.sin(2 * math.pi * 120 * t) + 0.12 * math.sin(2 * math.pi * 240 * t)
        # Low-pass filtered pink-ish shop chatter babble
        white = rng.uniform(-1.0, 1.0)
        lp_prev = 0.85 * lp_prev + 0.15 * white
        babble = 0.65 * lp_prev * (0.7 + 0.3 * math.sin(2 * math.pi * 2.3 * t))
        horn = 0.0
        if include_horns:
            # Dual-tone auto-rickshaw horn bursts (0.35s every ~1.8s)
            phase = t % 1.8
            if 0.45 <= phase <= 0.80:
                horn = 0.85 * (
                    math.sin(2 * math.pi * 440 * t) + 0.7 * math.sin(2 * math.pi * 554 * t)
                )
        noise.append(hum + babble + horn)
    return noise


def synthesize_fixture(case: EvalCase) -> dict[str, Any]:
    """Build 16 kHz mono WAV fixture for a test case and return SNR / RMS diagnostics."""
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    wav_path = FIXTURES_DIR / f"{case.case_id}_{case.noise_tier}.wav"

    if case.noise_tier == "noise_only":
        n_samples = int(2.5 * SAMPLE_RATE)
        raw_noise = _generate_shop_noise(n_samples, seed=999, include_horns=True)
        # Scale to realistic moderate ambient level (~ -28 dBFS)
        nr = _rms(raw_noise) or 1.0
        target = 1200.0
        samples = [int(x * (target / nr)) for x in raw_noise]
        _write_wav_pcm16(wav_path, samples)
        return {
            "wav_path": str(wav_path),
            "duration_sec": round(len(samples) / SAMPLE_RATE, 2),
            "measured_snr_db": None,
            "rms_norm": round(_rms(samples) / 32768.0, 4),
            "tts_generated": True,
        }

    clean_path = FIXTURES_DIR / f"{case.case_id}_clean_src.wav"
    tts_ok = False
    if shutil.which("say") and shutil.which("afconvert") and case.spoken_tts:
        aiff_path = FIXTURES_DIR / f"{case.case_id}.aiff"
        try:
            subprocess.run(
                ["say", "-v", case.voice, case.spoken_tts, "-o", str(aiff_path)],
                check=True,
                capture_output=True,
                timeout=15,
            )
            subprocess.run(
                ["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff_path), str(clean_path)],
                check=True,
                capture_output=True,
                timeout=15,
            )
            aiff_path.unlink(missing_ok=True)
            if clean_path.exists() and len(_read_wav_pcm16(clean_path)) > 1600:
                tts_ok = True
        except Exception:
            pass

    if not tts_ok:
        # Fallback speech-envelope tone burst so DSP/SNR tests remain runnable on headless Linux
        n_samples = int(2.2 * SAMPLE_RATE)
        speech_samples = [
            int(6000 * math.sin(2 * math.pi * (220 + 80 * math.sin(2 * math.pi * 3 * (i / SAMPLE_RATE))) * (i / SAMPLE_RATE)))
            for i in range(n_samples)
        ]
    else:
        speech_samples = _read_wav_pcm16(clean_path)

    # Pad 300ms silence at start & 700ms silence at end for realistic VAD framing
    pad_start = [0] * int(0.3 * SAMPLE_RATE)
    pad_end = [0] * int(0.7 * SAMPLE_RATE)
    padded_speech = pad_start + speech_samples + pad_end

    if case.snr_db is None:
        _write_wav_pcm16(wav_path, padded_speech)
        return {
            "wav_path": str(wav_path),
            "duration_sec": round(len(padded_speech) / SAMPLE_RATE, 2),
            "measured_snr_db": None,
            "rms_norm": round(_rms(padded_speech) / 32768.0, 4),
            "tts_generated": tts_ok,
        }

    speech_rms = _rms(speech_samples) or 1.0
    raw_noise = _generate_shop_noise(
        len(padded_speech),
        seed=sum(ord(c) for c in case.case_id),
        include_horns=(case.noise_tier == "horn_5db"),
    )
    noise_rms = _rms(raw_noise) or 1.0
    target_noise_rms = speech_rms / (10 ** (case.snr_db / 20.0))
    scale = target_noise_rms / noise_rms

    mixed = [int(padded_speech[i] + raw_noise[i] * scale) for i in range(len(padded_speech))]
    _write_wav_pcm16(wav_path, mixed)
    actual_snr = 20.0 * math.log10(speech_rms / (_rms([x * scale for x in raw_noise]) or 1.0))
    return {
        "wav_path": str(wav_path),
        "duration_sec": round(len(mixed) / SAMPLE_RATE, 2),
        "measured_snr_db": round(actual_snr, 2),
        "rms_norm": round(_rms(mixed) / 32768.0, 4),
        "tts_generated": tts_ok,
    }


def run_offline_eval() -> dict[str, Any]:
    """Verify audio fixture SNR synthesis + Indic/code-switched tool matching offline."""
    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store

    results: list[dict[str, Any]] = []
    # 1. Verify audio fixture generation + SNR accuracy
    for case in EVAL_CASES:
        fx = synthesize_fixture(case)
        results.append({"case_id": case.case_id, "noise_tier": case.noise_tier, **fx})

    # 2. Verify code-switched + Devanagari + Telugu NLU tool extraction offline
    nlu_checks = [
        ("Bhaiya, do crate toned doodh bhejo", "SKU-101"),
        ("तीन क्रेट दूध भेजो", "SKU-101"),
        ("రెండు క్రేట్ పాలు పంపించు", "SKU-101"),
        ("पांच किलो चीनी चाहिए", "SKU-201"),
        ("ఐదు కిలో చక్కెర కావాలి", "SKU-201"),
        ("కందిపప్పు పంపించు", "SKU-401"),
        ("వంట నూనె రెండు ప్యాకెట్", "SKU-501"),
        ("हल्दी पाउडर भेजो", "SKU-603"),
    ]
    nlu_passed = 0
    for query, exp_sku in nlu_checks:
        res = search_catalog(query)
        top_sku = res["matches"][0]["sku_id"] if res["matches"] else None
        ok = top_sku == exp_sku
        if ok:
            nlu_passed += 1

    # 3. Verify OOS substitution + Smart Reorder tool
    oos = check_stock("SKU-201", 1)
    sub_ok = (oos.get("available") is False) and (oos.get("substitute", {}).get("sku_id") == "SKU-202") and (oos.get("substitute", {}).get("suggested_qty") == 5)
    reorder = get_last_order("RET-001")
    reorder_ok = bool(reorder.get("has_previous_order"))

    summary = {
        "mode": "offline",
        "fixtures_generated": len(results),
        "tts_voices_active": sum(1 for r in results if r["tts_generated"]),
        "nlu_indic_accuracy_pct": round(100.0 * nlu_passed / len(nlu_checks), 1),
        "oos_substitute_ok": sub_ok,
        "smart_reorder_ok": reorder_ok,
        "fixtures": results,
    }
    return summary


async def _eval_single_live_case(case: EvalCase) -> dict[str, Any]:
    """Stream a single noisy 16kHz WAV file into Gemini Live and record tools, transcript, latency."""
    fx = synthesize_fixture(case)
    wav_path = Path(fx["wav_path"])
    if not fx["tts_generated"] and case.noise_tier != "noise_only":
        return {
            "case_id": case.case_id,
            "skipped": True,
            "reason": "macOS TTS speech audio unavailable in current environment",
        }

    store = LocalCSVStore()
    store.reset_from_seed()
    sdb._STORE_SINGLETON = store
    retailers = {r["retailer_id"].upper(): r for r in store.get_retailers()}
    retailer = retailers.get(
        "RET-004" if case.lang_profile == "Hi+Te+En" else ("RET-001" if case.lang_profile == "Te+En" else "RET-002"),
        next(iter(retailers.values())),
    )

    settings = get_settings()
    instruction = build_system_instruction(retailer, _format_sku_directory_without_prices())
    live_config = build_live_connect_config(instruction)
    client = _create_genai_client()

    with wave.open(str(wav_path), "rb") as wf:
        pcm_bytes = wf.readframes(wf.getnframes())

    chunk_size = 3200  # 100ms @ 16kHz * 2 bytes
    called_tools: list[dict[str, Any]] = []
    checked_skus: dict[str, int] = {}
    offered_sub = False
    confirmed_created = False
    user_transcript = ""
    agent_transcript = ""
    first_audio_ms: int | None = None
    total_tokens = 0
    interrupted_count = 0

    async with client.aio.live.connect(
        model=settings.gemini_live_model, config=live_config
    ) as live_session:
        stream_end_time: float | None = None

        async def sender() -> None:
            nonlocal stream_end_time
            for offset in range(0, len(pcm_bytes), chunk_size):
                chunk = pcm_bytes[offset : offset + chunk_size]
                await live_session.send_realtime_input(
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )
                await asyncio.sleep(0.08)
            stream_end_time = time.monotonic()
            await live_session.send_realtime_input(audio_stream_end=True)

        async def receiver() -> None:
            nonlocal user_transcript, agent_transcript, first_audio_ms, total_tokens
            nonlocal offered_sub, confirmed_created, interrupted_count
            while True:
                turn_done = False
                async for response in live_session.receive():
                    sc = response.server_content
                    if sc is not None:
                        if sc.interrupted:
                            interrupted_count += 1
                        if sc.input_transcription and sc.input_transcription.text:
                            user_transcript += sc.input_transcription.text
                        if sc.output_transcription and sc.output_transcription.text:
                            agent_transcript += sc.output_transcription.text
                        if sc.model_turn and sc.model_turn.parts and first_audio_ms is None:
                            for p in sc.model_turn.parts:
                                if p.inline_data and p.inline_data.data:
                                    base_t = stream_end_time or start_t
                                    first_audio_ms = max(1, round((time.monotonic() - base_t) * 1000))
                                    break
                        if sc.turn_complete:
                            turn_done = True

                    if response.tool_call and response.tool_call.function_calls:
                        fn_responses: list[types.FunctionResponse] = []
                        for fc in response.tool_call.function_calls:
                            fn_name = fc.name or ""
                            fn_args = dict(fc.args or {})
                            fn = TOOL_REGISTRY.get(fn_name)
                            res = fn(**fn_args) if fn else {"error": f"Unknown tool {fn_name}"}
                            called_tools.append({"name": fn_name, "args": fn_args, "result": res})

                            if fn_name == "check_stock" and res.get("found"):
                                sku = str(res["sku_id"]).upper()
                                checked_skus[sku] = int(res.get("requested_qty", 1))
                                if res.get("available") is False and res.get("substitute"):
                                    offered_sub = True
                            elif fn_name == "create_order" and res.get("created"):
                                confirmed_created = True

                            fn_responses.append(
                                types.FunctionResponse(id=fc.id, name=fn_name, response={"result": res})
                            )
                        await live_session.send_tool_response(function_responses=fn_responses)

                    if response.usage_metadata and response.usage_metadata.total_token_count:
                        total_tokens = max(total_tokens, int(response.usage_metadata.total_token_count))

                    if turn_done:
                        break
                if turn_done and (agent_transcript.strip() or not called_tools):
                    break

        start_t = time.monotonic()
        send_task = asyncio.create_task(sender())
        recv_task = asyncio.create_task(receiver())
        try:
            await asyncio.wait_for(asyncio.gather(send_task, recv_task), timeout=25.0)
        except asyncio.TimeoutError:
            send_task.cancel()
            recv_task.cancel()

    # Score pass/fail for this case
    if case.forbid_confirmed_order:
        passed = not confirmed_created
        sku_recall = 1.0 if passed else 0.0
        qty_accuracy = 1.0 if passed else 0.0
    elif case.expect_tool:
        tool_names = {t["name"] for t in called_tools}
        passed = case.expect_tool in tool_names
        sku_recall = 1.0 if passed else 0.0
        qty_accuracy = 1.0 if passed else 0.0
    else:
        exp_set = set(case.expected_skus)
        matched_skus = exp_set.intersection(set(checked_skus.keys()))
        sku_recall = len(matched_skus) / len(exp_set) if exp_set else 1.0
        qty_hits = sum(
            1 for sku, exp_q in case.expected_qtys.items() if checked_skus.get(sku) == exp_q
        )
        qty_accuracy = qty_hits / len(case.expected_qtys) if case.expected_qtys else 1.0
        sub_pass = (not case.expect_substitute_for) or offered_sub
        passed = (sku_recall == 1.0) and (qty_accuracy == 1.0) and sub_pass

    return {
        "case_id": case.case_id,
        "category": case.category,
        "noise_tier": case.noise_tier,
        "measured_snr_db": fx["measured_snr_db"],
        "passed": passed,
        "sku_recall": round(sku_recall, 2),
        "qty_accuracy": round(qty_accuracy, 2),
        "offered_substitute": offered_sub,
        "confirmed_order_created": confirmed_created,
        "first_audio_latency_ms": first_audio_ms,
        "total_tokens": total_tokens,
        "user_transcript": user_transcript.strip(),
        "agent_transcript": agent_transcript.strip(),
        "tools_called": [t["name"] for t in called_tools],
        "checked_skus": checked_skus,
    }


async def run_live_eval() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for case in EVAL_CASES:
        print(f"Running {case.case_id} ({case.category})...", flush=True)
        try:
            row = await _eval_single_live_case(case)
        except Exception as exc:
            row = {"case_id": case.case_id, "category": case.category, "noise_tier": case.noise_tier, "passed": False, "error": str(exc)}
        rows.append(row)
        print(f"  -> pass={row.get('passed')} tools={row.get('tools_called')} transcript={row.get('user_transcript')!r}", flush=True)

    valid = [r for r in rows if not r.get("skipped") and "passed" in r]
    passed_cnt = sum(1 for r in valid if r["passed"])
    latencies = [r["first_audio_latency_ms"] for r in valid if r.get("first_audio_latency_ms")]
    tokens = [r["total_tokens"] for r in valid if r.get("total_tokens")]

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in ("clean", "shop_10db", "horn_5db", "noise_only"):
        tier_rows = [r for r in valid if r.get("noise_tier") == tier]
        if tier_rows:
            by_tier[tier] = {
                "cases": len(tier_rows),
                "passed": sum(1 for r in tier_rows if r["passed"]),
                "pass_rate_pct": round(100.0 * sum(1 for r in tier_rows if r["passed"]) / len(tier_rows), 1),
            }

    return {
        "mode": "live_gemini",
        "total_cases": len(valid),
        "passed_cases": passed_cnt,
        "overall_accuracy_pct": round(100.0 * passed_cnt / len(valid), 1) if valid else 0.0,
        "median_first_audio_ms": round(statistics.median(latencies)) if latencies else None,
        "avg_tokens_per_turn": round(statistics.mean(tokens)) if tokens else None,
        "by_noise_tier": by_tier,
        "cases": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="KiranaKart Noisy Code-Switched Audio Eval")
    parser.add_argument("--live", action="store_true", help="Run live audio streaming against Gemini Live API")
    parser.add_argument("--offline", action="store_true", help="Run offline audio fixture + Indic NLU verification")
    args = parser.parse_args()

    if args.live:
        report = asyncio.run(run_live_eval())
    else:
        report = run_offline_eval()

    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
