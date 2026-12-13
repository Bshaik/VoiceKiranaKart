import { useEffect, useRef, useState } from "react";
import { MicPcmStreamer, PcmAudioPlayer } from "../audio/pcmStream";

interface Retailer {
  retailer_id: string;
  shop_name: string;
  owner_name: string;
  email: string;
  preferred_lang: string;
}

interface CartLine {
  sku_id: string;
  item_name: string;
  unit: string;
  qty: number;
  price_inr: number;
  subtotal_inr: number;
}

interface FeedEntry {
  id: string;
  kind: "user" | "agent" | "tool" | "system";
  text: string;
  badge?: string;
}

const DEMO_UTTERANCES = [
  {
    label: "Telugu Order",
    lang: "Te",
    text: "Anna, rendu crate toned paalu pampinchu",
  },
  {
    label: "Hindi Order",
    lang: "Hi",
    text: "Bhaiya, do crate toned doodh bhejo",
  },
  {
    label: "English Order",
    lang: "En",
    text: "Please send two crates of toned milk",
  },
  {
    label: "OOS Sugar (Te)",
    lang: "Te",
    text: "Anna, oka pack 5 kilo chakkera pampinchu",
  },
  {
    label: "OOS Sugar (Hi)",
    lang: "Hi",
    text: "Ab paanch kilo cheeni bhi add karo bhaiya",
  },
  {
    label: "OOS Sugar (En)",
    lang: "En",
    text: "Also add one pack of 5 kg sugar",
  },
  {
    label: "Barge-in 3 Crates (Te)",
    lang: "Te",
    text: "Kaadu kaadu, rendu kaadu moodu crate toned paalu cheyandi, 5 packet 1 kilo chakkera okay",
  },
  {
    label: "Barge-in 3 Crates (Hi)",
    lang: "Hi",
    text: "Nahi nahi ruko, do nahi teen crate toned milk karo, aur haan 5 packet 1 kilo cheeni chalega",
  },
  {
    label: "Smart Reorder (Te)",
    lang: "Te",
    text: "Anna, mundu order laga repeat cheyandi",
  },
  {
    label: "Smart Reorder (Hi)",
    lang: "Hi",
    text: "Bhaiya, pichle hafte wala order repeat karo",
  },
  {
    label: "Confirm (Te)",
    lang: "Te",
    text: "Avunu, order confirm cheyandi",
  },
  {
    label: "Confirm (Hi)",
    lang: "Hi",
    text: "Haan theek hai, order confirm karke bhej do",
  },
  {
    label: "Confirm (En)",
    lang: "En",
    text: "Yes, please confirm the order",
  },
];

function formatAllowedLanguages(prefLang?: string): string {
  const tags = (prefLang || "")
    .replace(/,/g, "+")
    .split("+")
    .map((t) => t.trim())
    .filter(Boolean);
  const names: string[] = [];
  for (const tag of tags) {
    if (tag === "Te" && !names.includes("Telugu")) names.push("Telugu");
    else if (tag === "Hi" && !names.includes("Hindi")) names.push("Hindi");
    else if (tag === "En" && !names.includes("English")) names.push("English");
  }
  if (names.length === 0) return "Hindi, Telugu, or English";
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} or ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, or ${names[names.length - 1]}`;
}

export default function OrderPage() {
  const [retailers, setRetailers] = useState<Retailer[]>([]);
  const [selectedRetailerId, setSelectedRetailerId] = useState("RET-001");
  const [callState, setCallState] = useState<"idle" | "connecting" | "live">("idle");
  const [muted, setMuted] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [agentSpeaking, setAgentSpeaking] = useState(false);
  const [firstLatencyMs, setFirstLatencyMs] = useState<number | null>(null);
  const [sessionUsage, setSessionUsage] = useState<{
    totalTokens: number;
    aiCostInr: number;
    durationSec: number;
  } | null>(null);
  const [storageMode, setStorageMode] = useState<string>("local_csv");
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const [feed, setFeed] = useState<FeedEntry[]>([]);
  const [cartItems, setCartItems] = useState<CartLine[]>([]);
  const [cartTotal, setCartTotal] = useState<number>(0);
  const [confirmedOrder, setConfirmedOrder] = useState<{
    order_id: string;
    total_inr: number;
    gross_margin_inr?: number;
    ai_cost_inr?: number;
    status: string;
    receiptSent?: boolean;
    receiptMode?: string;
    recipient?: string;
    receiptError?: string;
  } | null>(null);
  const [textDraft, setTextDraft] = useState("");

  const wsRef = useRef<WebSocket | null>(null);
  const micRef = useRef<MicPcmStreamer | null>(null);
  const playerRef = useRef<PcmAudioPlayer | null>(null);
  const feedEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    fetch("/api/retailers")
      .then((r) => r.json())
      .then((d) => {
        if (Array.isArray(d.retailers) && d.retailers.length > 0) {
          setRetailers(d.retailers);
          const tri = d.retailers.find((x: Retailer) => x.retailer_id === "RET-004");
          setSelectedRetailerId(tri ? tri.retailer_id : d.retailers[0].retailer_id);
        }
      })
      .catch(() => {});

    fetch("/api/health")
      .then((r) => r.json())
      .then((h) => {
        if (h.storage_mode) setStorageMode(String(h.storage_mode));
      })
      .catch(() => {});

    return () => {
      stopCall();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [feed]);

  const appendOrMergeTranscript = (speaker: "user" | "agent", chunk: string, isFinalTurn = false) => {
    setFeed((prev) => {
      if (!isFinalTurn && prev.length > 0) {
        const last = prev[prev.length - 1];
        if (last.kind === speaker) {
          const updated = [...prev];
          updated[updated.length - 1] = {
            ...last,
            text: last.text + chunk,
          };
          return updated;
        }
      }
      return [
        ...prev,
        {
          id: `${Date.now()}-${Math.random()}`,
          kind: speaker,
          text: chunk,
        },
      ];
    });
  };

  const addSystemOrToolEvent = (kind: "tool" | "system", text: string, badge?: string) => {
    setFeed((prev) => [
      ...prev,
      { id: `${Date.now()}-${Math.random()}`, kind, text, badge },
    ]);
  };

  const startCall = async () => {
    setErrorBanner(null);
    setConfirmedOrder(null);
    setCartItems([]);
    setCartTotal(0);
    setFirstLatencyMs(null);
    setSessionUsage(null);
    setFeed([]);
    setCallState("connecting");

    const player = new PcmAudioPlayer((speaking) => {
      setAgentSpeaking(speaking);
      micRef.current?.setAgentSpeaking(speaking);
    });
    playerRef.current = player;

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/order/${selectedRetailerId}`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onmessage = async (ev) => {
      const msg = JSON.parse(ev.data);

      if (msg.type === "session_ready") {
        setStorageMode(msg.storage_mode || "local_csv");
        setCallState("live");
        const langLabel = formatAllowedLanguages(msg.retailer?.preferred_lang);
        addSystemOrToolEvent(
          "system",
          `Connected to KiranaKart Voice Desk (${msg.retailer?.shop_name} · ${msg.retailer?.preferred_lang}). Start speaking in ${langLabel}!`,
          "LIVE"
        );

        try {
          const mic = new MicPcmStreamer();
          micRef.current = mic;
          await mic.start(
            (pcmB64) => {
              if (ws.readyState === WebSocket.OPEN) {
                ws.send(JSON.stringify({ type: "audio_chunk", pcm_b64: pcmB64 }));
              }
            },
            (rms) => setMicLevel(rms)
          );
        } catch (micErr) {
          addSystemOrToolEvent(
            "system",
            `Microphone permission unavailable (${String(micErr)}). You can still use the quick voice-turn chips & text input below!`,
            "TEXT MODE"
          );
        }
      } else if (msg.type === "audio_out") {
        const rateMatch = String(msg.mime_type || "").match(/rate=(\d+)/);
        const rate = rateMatch ? Number(rateMatch[1]) : 24000;
        player.enqueuePcmBase64(msg.pcm_b64, rate);
      } else if (msg.type === "interrupted") {
        const flushedMs = player.flush();
        if (flushedMs >= 250) {
          addSystemOrToolEvent(
            "system",
            "Mid-sentence barge-in detected — audio playback flushed immediately.",
            "BARGE-IN"
          );
        }
      } else if (msg.type === "transcript") {
        appendOrMergeTranscript(
          msg.speaker === "user" ? "user" : "agent",
          msg.text,
          Boolean(msg.final)
        );
      } else if (msg.type === "cart_update") {
        setCartItems(msg.items || []);
        setCartTotal(Number(msg.total_inr || 0));
      } else if (msg.type === "order_confirmed") {
        const ord = msg.order;
        if (Array.isArray(ord.line_items)) {
          setCartItems(ord.line_items);
        }
        setCartTotal(Number(ord.total_inr || 0));
        setConfirmedOrder({
          order_id: ord.order_id,
          total_inr: ord.total_inr,
          gross_margin_inr: ord.gross_margin_inr,
          ai_cost_inr: ord.economics?.ai_cost_inr,
          status: ord.status,
        });
      } else if (msg.type === "receipt_sent") {
        setConfirmedOrder((prev) =>
          prev
            ? {
                ...prev,
                receiptSent: Boolean(msg.receipt?.sent),
                receiptMode: msg.receipt?.delivery_mode,
                recipient: msg.receipt?.recipient,
                receiptError: msg.receipt?.error,
              }
            : prev
        );
      } else if (msg.type === "metric" && msg.first_audio_latency_ms) {
        setFirstLatencyMs(Number(msg.first_audio_latency_ms));
      } else if (msg.type === "usage" && msg.total_token_count) {
        setSessionUsage({
          totalTokens: Number(msg.total_token_count),
          aiCostInr: Number(msg.estimated_ai_cost_inr || 0),
          durationSec: Number(msg.call_duration_sec || 0),
        });
      } else if (msg.type === "error") {
        setErrorBanner(msg.message || "Voice connection error");
        stopCall();
      }
    };

    ws.onerror = () => {
      setErrorBanner("WebSocket connection failed. Ensure FastAPI backend is running on port 8000.");
      stopCall();
    };

    ws.onclose = () => {
      setCallState("idle");
      setMicLevel(0);
    };
  };

  const stopCall = () => {
    micRef.current?.stop();
    micRef.current = null;
    playerRef.current?.close();
    playerRef.current = null;
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.close();
    }
    wsRef.current = null;
    setCallState("idle");
    setMuted(false);
    setMicLevel(0);
    setAgentSpeaking(false);
  };

  const toggleMute = () => {
    const next = !muted;
    setMuted(next);
    micRef.current?.setMuted(next);
  };

  const sendUtterance = (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    // Flush ongoing agent audio if user barges in with a quick chip/text turn
    playerRef.current?.flush();
    wsRef.current.send(JSON.stringify({ type: "text_turn", text: trimmed }));
    setTextDraft("");
  };

  const activeRetailer = retailers.find((r) => r.retailer_id === selectedRetailerId);
  const activeLangLabel = formatAllowedLanguages(activeRetailer?.preferred_lang);
  const allowedTags = new Set(
    (activeRetailer?.preferred_lang || "Hi+Te+En")
      .replace(/,/g, "+")
      .split("+")
      .map((t) => t.trim())
      .filter(Boolean)
  );
  const visibleUtterances = DEMO_UTTERANCES.filter((u) => allowedTags.has(u.lang));

  return (
    <div style={{ maxWidth: 1120, margin: "0 auto", display: "grid", gridTemplateColumns: "minmax(340px, 420px) 1fr", gap: 20 }}>
      {/* Left Column: Phone-Style Voice Call & Session Cart */}
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 14, padding: 20 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
            <span style={{ fontSize: 12, fontWeight: 700, letterSpacing: "0.06em", color: "#0f766e", textTransform: "uppercase" }}>
              Retailer Phone Ordering
            </span>
            <span
              style={{
                fontSize: 11,
                padding: "3px 8px",
                borderRadius: 999,
                background: storageMode === "google_sheets" ? "#dcfce7" : "#f1f5f9",
                color: storageMode === "google_sheets" ? "#166534" : "#475569",
                fontWeight: 600,
              }}
            >
              {storageMode === "google_sheets" ? "Google Sheets Live" : "Local CSV Sandbox"}
            </span>
          </div>

          <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#475569", marginBottom: 6 }}>
            Select Kirana Store Profile
          </label>
          <select
            value={selectedRetailerId}
            disabled={callState !== "idle"}
            onChange={(e) => setSelectedRetailerId(e.target.value)}
            style={{
              width: "100%",
              padding: "10px 12px",
              borderRadius: 8,
              border: "1px solid #cbd5e1",
              fontSize: 14,
              fontWeight: 500,
              marginBottom: 8,
              background: callState === "idle" ? "#ffffff" : "#f8fafc",
            }}
          >
            {retailers.map((r) => (
              <option key={r.retailer_id} value={r.retailer_id}>
                {r.shop_name} ({r.preferred_lang})
              </option>
            ))}
          </select>

          {activeRetailer && (
            <div style={{ fontSize: 12, color: "#64748b", marginBottom: 16 }}>
              Owner: <strong>{activeRetailer.owner_name}</strong> · Receipt: {activeRetailer.email}
            </div>
          )}

          {/* Call Status & Waveform Meter */}
          <div
            style={{
              background: callState === "live" ? "#f0fdf4" : "#f8fafc",
              border: `1px solid ${callState === "live" ? "#86efac" : "#e2e8f0"}`,
              borderRadius: 12,
              padding: 16,
              textAlign: "center",
              marginBottom: 14,
            }}
          >
            <div style={{ fontSize: 13, fontWeight: 600, color: callState === "live" ? "#15803d" : "#475569", marginBottom: 10 }}>
              {callState === "idle" && "Ready to place voice restock order"}
              {callState === "connecting" && "Connecting to Gemini Live Voice Desk..."}
              {callState === "live" && (agentSpeaking ? "KiranaKart Agent Speaking (Interrupt anytime!)" : muted ? "Mic Muted" : "Listening (16 kHz PCM · Noise Suppression + VAD ON)")}
            </div>

            {/* Live Mic Level Bar */}
            <div style={{ height: 8, background: "#e2e8f0", borderRadius: 999, overflow: "hidden", marginBottom: 14 }}>
              <div
                style={{
                  height: "100%",
                  width: `${callState === "live" ? Math.max(6, Math.round(micLevel * 100)) : 0}%`,
                  background: agentSpeaking ? "#0284c7" : "#16a34a",
                  transition: "width 80ms linear",
                }}
              />
            </div>

            <div style={{ display: "flex", gap: 10, justifyContent: "center" }}>
              {callState === "idle" ? (
                <button
                  onClick={startCall}
                  style={{
                    background: "#0f766e",
                    color: "#ffffff",
                    border: "none",
                    borderRadius: 999,
                    padding: "12px 24px",
                    fontSize: 15,
                    fontWeight: 600,
                    cursor: "pointer",
                  }}
                >
                  Call Distributor Desk
                </button>
              ) : (
                <>
                  <button
                    onClick={toggleMute}
                    disabled={callState !== "live"}
                    style={{
                      background: muted ? "#fef3c7" : "#ffffff",
                      color: muted ? "#92400e" : "#334155",
                      border: "1px solid #cbd5e1",
                      borderRadius: 999,
                      padding: "10px 18px",
                      fontSize: 14,
                      fontWeight: 600,
                      cursor: "pointer",
                    }}
                  >
                    {muted ? "Unmute Mic" : "Mute Mic"}
                  </button>
                  <button
                    onClick={stopCall}
                    style={{
                      background: "#dc2626",
                      color: "#ffffff",
                      border: "none",
                      borderRadius: 999,
                      padding: "10px 22px",
                      fontSize: 14,
                      fontWeight: 600,
                      cursor: "pointer",
                    }}
                  >
                    End Call
                  </button>
                </>
              )}
            </div>

            {(firstLatencyMs !== null || sessionUsage !== null) && (
              <div style={{ marginTop: 10, fontSize: 11, color: "#64748b", display: "flex", justifyContent: "center", gap: 10, flexWrap: "wrap" }}>
                {firstLatencyMs !== null && (
                  <span>
                    First-audio: <strong>{firstLatencyMs} ms</strong>
                  </span>
                )}
                {sessionUsage && (
                  <span>
                    · Tokens: <strong>{sessionUsage.totalTokens.toLocaleString("en-IN")}</strong> · Est. AI Cost:{" "}
                    <strong>₹{sessionUsage.aiCostInr.toFixed(2)}</strong>
                  </span>
                )}
              </div>
            )}
          </div>

          {errorBanner && (
            <div style={{ background: "#fef2f2", border: "1px solid #fecaca", color: "#991b1b", padding: 12, borderRadius: 8, fontSize: 13 }}>
              <strong>Setup Notice:</strong> {errorBanner}
            </div>
          )}
        </div>

        {/* Live Session Cart Card */}
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 14, padding: 20 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
            <h3 style={{ margin: 0, fontSize: 16 }}>Live Session Cart</h3>
            <span style={{ fontSize: 12, color: "#64748b" }}>{cartItems.length} SKUs</span>
          </div>

          {cartItems.length === 0 ? (
            <p style={{ margin: 0, fontSize: 13, color: "#94a3b8" }}>
              Items appear here automatically as KiranaKart checks stock and resolves quantities.
            </p>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {cartItems.map((item) => (
                <div
                  key={item.sku_id}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    paddingBottom: 8,
                    borderBottom: "1px solid #f1f5f9",
                    fontSize: 13,
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600 }}>{item.item_name}</div>
                    <div style={{ fontSize: 12, color: "#64748b" }}>
                      {item.qty} {item.unit} × ₹{item.price_inr} ({item.sku_id})
                    </div>
                  </div>
                  <div style={{ fontWeight: 700 }}>₹{item.subtotal_inr.toLocaleString("en-IN")}</div>
                </div>
              ))}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", paddingTop: 6, fontSize: 16, fontWeight: 700 }}>
                <span>Running Total</span>
                <span style={{ color: "#0f766e" }}>₹{cartTotal.toLocaleString("en-IN")}</span>
              </div>
            </div>
          )}

          {confirmedOrder && (
            <div style={{ marginTop: 14, background: "#f0fdf4", border: "1px solid #86efac", borderRadius: 10, padding: 12, fontSize: 13, color: "#14532d" }}>
              <div style={{ fontWeight: 700, fontSize: 14 }}>
                Order {confirmedOrder.order_id} Saved ({confirmedOrder.status})
              </div>
              <div style={{ marginTop: 4 }}>
                Total ₹{confirmedOrder.total_inr.toLocaleString("en-IN")} logged to database.
                {confirmedOrder.receiptSent && confirmedOrder.receiptMode && (
                  <span>
                    {" "}
                    · Receipt sent ({confirmedOrder.receiptMode} → {confirmedOrder.recipient})
                  </span>
                )}
                {confirmedOrder.receiptSent === false && confirmedOrder.receiptError && (
                  <span style={{ color: "#b91c1c" }}>
                    {" "}
                    · Receipt error: {confirmedOrder.receiptError}
                  </span>
                )}
              </div>
              {(confirmedOrder.gross_margin_inr !== undefined || confirmedOrder.ai_cost_inr !== undefined) && (
                <div style={{ marginTop: 6, fontSize: 12, color: "#166534", fontWeight: 600 }}>
                  Unit Economics: Gross Margin ₹{(confirmedOrder.gross_margin_inr ?? 0).toLocaleString("en-IN")} · AI Call Cost ₹
                  {(confirmedOrder.ai_cost_inr ?? 0).toFixed(2)} (vs. ₹28.00 manual desk)
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Right Column: Live Transcript, Tool Call Stream & Quick Utterance Bar */}
      <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 14, display: "flex", flexDirection: "column", height: "calc(100vh - 110px)", minHeight: 540 }}>
        <div style={{ padding: "14px 20px", borderBottom: "1px solid #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div>
            <strong style={{ fontSize: 15 }}>Live Voice Transcript &amp; ADK Tool Stream</strong>
            <div style={{ fontSize: 12, color: "#64748b" }}>
              Shows code-switching, mid-sentence barge-in, stock substitution &amp; read-back confirmation
            </div>
          </div>
        </div>

        <div style={{ flex: 1, overflowY: "auto", padding: 18, display: "flex", flexDirection: "column", gap: 10 }}>
          {feed.length === 0 ? (
            <div style={{ margin: "auto", textAlign: "center", color: "#94a3b8", maxWidth: 420 }}>
              <p style={{ fontSize: 14, fontWeight: 600, color: "#475569", marginBottom: 6 }}>
                Start a call on the left to stream live audio
              </p>
              <p style={{ fontSize: 13, margin: 0 }}>
                Try speaking: <em>&ldquo;Bhaiya, do crate toned milk aur 5 kilo sugar bhejo&rdquo;</em> — then interrupt mid-reply with <em>&ldquo;Nahi nahi, teen crate milk karo!&rdquo;</em>
              </p>
            </div>
          ) : (
            feed.map((entry) => {
              if (entry.kind === "user") {
                return (
                  <div
                    key={entry.id}
                    style={{
                      alignSelf: "flex-end",
                      background: "#0f766e",
                      color: "#ffffff",
                      padding: "10px 14px",
                      borderRadius: "14px 14px 2px 14px",
                      maxWidth: "78%",
                      fontSize: 14,
                    }}
                  >
                    <div style={{ fontSize: 10, opacity: 0.8, marginBottom: 2 }}>RETAILER</div>
                    {entry.text}
                  </div>
                );
              }
              if (entry.kind === "agent") {
                return (
                  <div
                    key={entry.id}
                    style={{
                      alignSelf: "flex-start",
                      background: "#f1f5f9",
                      color: "#0f172a",
                      padding: "10px 14px",
                      borderRadius: "14px 14px 14px 2px",
                      maxWidth: "78%",
                      fontSize: 14,
                    }}
                  >
                    <div style={{ fontSize: 10, color: "#0f766e", fontWeight: 700, marginBottom: 2 }}>
                      KIRANAKART AGENT
                    </div>
                    {entry.text}
                  </div>
                );
              }
              return (
                <div
                  key={entry.id}
                  style={{
                    alignSelf: "center",
                    background: entry.kind === "tool" ? "#eff6ff" : "#fefce8",
                    border: `1px solid ${entry.kind === "tool" ? "#bfdbfe" : "#fde68a"}`,
                    color: entry.kind === "tool" ? "#1e40af" : "#854d0e",
                    padding: "6px 12px",
                    borderRadius: 8,
                    fontSize: 12,
                    fontFamily: entry.kind === "tool" ? "ui-monospace, SFMono-Regular, Menlo, monospace" : "inherit",
                    maxWidth: "92%",
                  }}
                >
                  {entry.badge && (
                    <strong style={{ marginRight: 6 }}>[{entry.badge}]</strong>
                  )}
                  {entry.text}
                </div>
              );
            })
          )}
          <div ref={feedEndRef} />
        </div>

        {/* Quick Demo Chips + Hybrid Voice/Text Bar */}
        <div style={{ padding: "12px 16px", borderTop: "1px solid #e2e8f0", background: "#f8fafc", borderRadius: "0 0 14px 14px" }}>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 8 }}>
            {visibleUtterances.map((u) => (
              <button
                key={u.label}
                disabled={callState !== "live"}
                onClick={() => sendUtterance(u.text)}
                style={{
                  fontSize: 11,
                  padding: "4px 10px",
                  borderRadius: 999,
                  border: "1px solid #cbd5e1",
                  background: callState === "live" ? "#ffffff" : "#f1f5f9",
                  color: callState === "live" ? "#0f172a" : "#94a3b8",
                  cursor: callState === "live" ? "pointer" : "not-allowed",
                }}
                title={u.text}
              >
                {u.label}
              </button>
            ))}
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendUtterance(textDraft);
            }}
            style={{ display: "flex", gap: 8 }}
          >
            <input
              type="text"
              value={textDraft}
              disabled={callState !== "live"}
              onChange={(e) => setTextDraft(e.target.value)}
              placeholder={
                callState === "live"
                  ? `Speak into mic, or type in ${activeLangLabel} here to trigger live voice + tools...`
                  : "Start call first to enable live voice & quick turns..."
              }
              style={{
                flex: 1,
                padding: "9px 12px",
                borderRadius: 8,
                border: "1px solid #cbd5e1",
                fontSize: 13,
              }}
            />
            <button
              type="submit"
              disabled={callState !== "live" || !textDraft.trim()}
              style={{
                padding: "9px 16px",
                borderRadius: 8,
                border: "none",
                background: callState === "live" ? "#0f766e" : "#cbd5e1",
                color: "#ffffff",
                fontWeight: 600,
                fontSize: 13,
                cursor: callState === "live" ? "pointer" : "not-allowed",
              }}
            >
              Send
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
