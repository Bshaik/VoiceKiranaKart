import { useCallback, useEffect, useState } from "react";

interface OrderEconomics {
  gross_margin_inr: number;
  ai_cost_inr: number;
  human_baseline_inr: number;
  net_ops_savings_inr: number;
  net_contribution_inr: number;
  total_tokens: number;
  tokens_estimated: boolean;
  call_duration_sec: number;
  used_substitute: boolean;
  substitute_recovered_inr: number;
}

interface OrderRecord {
  order_id: string;
  timestamp: string;
  retailer_id: string;
  shop_name: string;
  items_summary: string;
  total_inr: number;
  status: string;
  language_tag: string;
  transcript: string;
  economics?: OrderEconomics;
}

interface UnitEconomicsSummary {
  order_count: number;
  measured_token_orders: number;
  avg_order_value_inr: number;
  total_gross_margin_inr: number;
  avg_gross_margin_inr: number;
  gross_margin_pct: number;
  avg_ai_cost_per_order_inr: number;
  total_ai_cost_inr: number;
  ai_cost_pct_of_gmv: number;
  human_cost_per_order_inr: number;
  net_ops_savings_per_order_inr: number;
  total_ops_savings_inr: number;
  net_contribution_per_order_inr: number;
  oos_substitute_orders: number;
  oos_revenue_recovered_inr: number;
  projected_monthly_savings_100_shops_inr: number;
}

interface HandoffRecord {
  handoff_id: string;
  timestamp: string;
  retailer_id: string;
  shop_name: string;
  reason: string;
  language_tag: string;
  transcript: string;
}

interface DashboardData {
  storage_mode: string;
  kpis: {
    orders_today: number;
    fully_automated: number;
    automation_rate_pct: number;
    handoffs_pending: number;
    total_revenue_inr: number;
  };
  unit_economics?: UnitEconomicsSummary;
  orders: OrderRecord[];
  handoffs: HandoffRecord[];
  out_of_stock_skus: Array<{
    sku_id: string;
    item_name: string;
    substitute_sku_id: string;
  }>;
}

export default function DashboardPage() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [expandedOrder, setExpandedOrder] = useState<string | null>(null);
  const [resetNotice, setResetNotice] = useState<string | null>(null);

  const loadDashboard = useCallback(() => {
    fetch("/api/dashboard")
      .then((r) => r.json())
      .then((d: DashboardData) => setData(d))
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadDashboard();
    const timer = setInterval(loadDashboard, 4000);
    return () => clearInterval(timer);
  }, [loadDashboard]);

  const handleResetStock = async () => {
    const res = await fetch("/api/reset-demo-stock", { method: "POST" });
    const json = await res.json();
    setResetNotice(json.message || "Demo stock restored.");
    loadDashboard();
    setTimeout(() => setResetNotice(null), 4000);
  };

  if (!data) {
    return <div style={{ maxWidth: 1120, margin: "0 auto" }}>Loading Distributor Ops Dashboard...</div>;
  }

  const { kpis, unit_economics, orders, handoffs, out_of_stock_skus } = data;

  return (
    <div style={{ maxWidth: 1120, margin: "0 auto", display: "flex", flexDirection: "column", gap: 20 }}>
      {/* Top Bar */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 22 }}>Distributor Operations Dashboard</h2>
          <div style={{ fontSize: 13, color: "#64748b", marginTop: 2 }}>
            Live wholesale voice orders, multilingual transcripts &amp; exception handoffs (auto-refreshing every 4s)
          </div>
        </div>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <span
            style={{
              fontSize: 12,
              padding: "5px 10px",
              borderRadius: 999,
              background: data.storage_mode === "google_sheets" ? "#dcfce7" : "#e2e8f0",
              color: data.storage_mode === "google_sheets" ? "#166534" : "#334155",
              fontWeight: 600,
            }}
          >
            DB: {data.storage_mode === "google_sheets" ? "KiranaKart_Master_DB (Google Sheets)" : "Local CSV Sandbox"}
          </span>
          <button
            onClick={handleResetStock}
            style={{
              padding: "7px 14px",
              borderRadius: 8,
              border: "1px solid #cbd5e1",
              background: "#ffffff",
              fontSize: 13,
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            Reset Demo Stock (5kg Sugar = 0)
          </button>
          <button
            onClick={loadDashboard}
            style={{
              padding: "7px 14px",
              borderRadius: 8,
              border: "none",
              background: "#0f766e",
              color: "#ffffff",
              fontSize: 13,
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            Refresh
          </button>
        </div>
      </div>

      {resetNotice && (
        <div style={{ background: "#f0fdf4", border: "1px solid #86efac", color: "#166534", padding: "10px 14px", borderRadius: 8, fontSize: 13 }}>
          {resetNotice}
        </div>
      )}

      {/* KPI Strip matching Slide 6 */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 14 }}>
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18 }}>
          <div style={{ fontSize: 28, fontWeight: 700 }}>{kpis.orders_today}</div>
          <div style={{ fontSize: 13, color: "#64748b", marginTop: 4 }}>Calls Handled Today</div>
        </div>
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18 }}>
          <div style={{ fontSize: 28, fontWeight: 700, color: "#15803d" }}>
            {kpis.fully_automated}{" "}
            <span style={{ fontSize: 16, fontWeight: 600 }}>({kpis.automation_rate_pct}%)</span>
          </div>
          <div style={{ fontSize: 13, color: "#64748b", marginTop: 4 }}>Fully Automated (Zero Human)</div>
        </div>
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18 }}>
          <div style={{ fontSize: 28, fontWeight: 700, color: kpis.handoffs_pending > 0 ? "#d97706" : "#0f172a" }}>
            {kpis.handoffs_pending}
          </div>
          <div style={{ fontSize: 13, color: "#64748b", marginTop: 4 }}>Staff Handoffs Pending</div>
        </div>
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18 }}>
          <div style={{ fontSize: 28, fontWeight: 700, color: "#0f766e" }}>
            ₹{kpis.total_revenue_inr.toLocaleString("en-IN")}
          </div>
          <div style={{ fontSize: 13, color: "#64748b", marginTop: 4 }}>Confirmed Order Value</div>
        </div>
      </div>

      {/* Unit Economics & Distributor ROI Panel */}
      {unit_economics && (
        <div style={{ background: "#ffffff", border: "1px solid #cbd5e1", borderRadius: 14, padding: 18 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
            <div>
              <strong style={{ fontSize: 15, color: "#0f172a" }}>Unit Economics &amp; Distributor ROI</strong>
              <span style={{ fontSize: 12, color: "#64748b", marginLeft: 10 }}>
                Gemini Live audio + Cloud Run cost vs. ₹{unit_economics.human_cost_per_order_inr}/order manual telesales baseline
              </span>
            </div>
            <span style={{ fontSize: 11, padding: "3px 10px", borderRadius: 999, background: "#f0fdf4", color: "#15803d", fontWeight: 700 }}>
              100-Shop Scale ROI: ₹{unit_economics.projected_monthly_savings_100_shops_inr.toLocaleString("en-IN")}/mo saved
            </span>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 12 }}>
            <div style={{ background: "#f8fafc", borderRadius: 10, padding: 12 }}>
              <div style={{ fontSize: 11, color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>
                Avg Order Value &amp; Margin
              </div>
              <div style={{ fontSize: 20, fontWeight: 700, color: "#0f172a", marginTop: 4 }}>
                ₹{unit_economics.avg_order_value_inr.toLocaleString("en-IN")}
              </div>
              <div style={{ fontSize: 12, color: "#15803d", marginTop: 2 }}>
                Gross Margin: ₹{unit_economics.avg_gross_margin_inr.toLocaleString("en-IN")}/ord ({unit_economics.gross_margin_pct}%)
              </div>
            </div>

            <div style={{ background: "#f8fafc", borderRadius: 10, padding: 12 }}>
              <div style={{ fontSize: 11, color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>
                AI Voice Cost / Order
              </div>
              <div style={{ fontSize: 20, fontWeight: 700, color: "#0369a1", marginTop: 4 }}>
                ₹{unit_economics.avg_ai_cost_per_order_inr.toFixed(2)}
              </div>
              <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
                {unit_economics.ai_cost_pct_of_gmv}% of GMV vs. ₹{unit_economics.human_cost_per_order_inr} manual
              </div>
            </div>

            <div style={{ background: "#f8fafc", borderRadius: 10, padding: 12 }}>
              <div style={{ fontSize: 11, color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>
                Net Ops Savings
              </div>
              <div style={{ fontSize: 20, fontWeight: 700, color: "#0f766e", marginTop: 4 }}>
                ₹{unit_economics.net_ops_savings_per_order_inr.toFixed(2)}/ord
              </div>
              <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
                ₹{unit_economics.total_ops_savings_inr.toLocaleString("en-IN")} saved today · Net contrib. ₹{unit_economics.net_contribution_per_order_inr.toLocaleString("en-IN")}
              </div>
            </div>

            <div style={{ background: "#f8fafc", borderRadius: 10, padding: 12 }}>
              <div style={{ fontSize: 11, color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>
                OOS Revenue Recovered
              </div>
              <div style={{ fontSize: 20, fontWeight: 700, color: "#b45309", marginTop: 4 }}>
                ₹{unit_economics.oos_revenue_recovered_inr.toLocaleString("en-IN")}
              </div>
              <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>
                Saved across {unit_economics.oos_substitute_orders} substitute-accepted order(s)
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Out of stock banner */}
      {out_of_stock_skus.length > 0 && (
        <div style={{ background: "#fffbeb", border: "1px solid #fde68a", borderRadius: 10, padding: "10px 16px", fontSize: 13, color: "#92400e" }}>
          <strong>Live Stockout Watch:</strong>{" "}
          {out_of_stock_skus.map((s) => (
            <span key={s.sku_id} style={{ marginRight: 14 }}>
              <code>{s.sku_id}</code> {s.item_name} (0 in stock → auto-offering substitute <code>{s.substitute_sku_id || "none"}</code>)
            </span>
          ))}
        </div>
      )}

      <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 18, alignItems: "start" }}>
        {/* Live Confirmed Orders Feed */}
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 14, overflow: "hidden" }}>
          <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0", fontWeight: 700, fontSize: 15 }}>
            Live Voice Orders ({orders.length})
          </div>
          <div style={{ display: "flex", flexDirection: "column" }}>
            {orders.map((ord) => {
              const isExpanded = expandedOrder === ord.order_id;
              return (
                <div
                  key={ord.order_id}
                  style={{ padding: "14px 18px", borderBottom: "1px solid #f1f5f9" }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <strong>{ord.order_id}</strong>
                      <span style={{ color: "#334155", fontWeight: 500 }}>{ord.shop_name}</span>
                      <span
                        style={{
                          fontSize: 11,
                          padding: "2px 8px",
                          borderRadius: 999,
                          background: "#e0f2fe",
                          color: "#0369a1",
                          fontWeight: 600,
                        }}
                      >
                        {ord.language_tag}
                      </span>
                      <span
                        style={{
                          fontSize: 11,
                          padding: "2px 8px",
                          borderRadius: 999,
                          background: "#dcfce7",
                          color: "#166534",
                          fontWeight: 600,
                        }}
                      >
                        CONFIRMED
                      </span>
                    </div>
                    <strong style={{ fontSize: 16, color: "#0f766e" }}>
                      ₹{Number(ord.total_inr).toLocaleString("en-IN")}
                    </strong>
                  </div>

                  <div style={{ fontSize: 13, color: "#475569", marginTop: 6 }}>{ord.items_summary}</div>

                  {ord.economics && (
                    <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 6, fontSize: 11, color: "#475569" }}>
                      <span>
                        Gross Margin: <strong>₹{ord.economics.gross_margin_inr.toLocaleString("en-IN")}</strong>
                      </span>
                      <span>
                        · AI Cost: <strong>₹{ord.economics.ai_cost_inr.toFixed(2)}</strong>
                        {ord.economics.tokens_estimated ? " (est.)" : ` (${ord.economics.total_tokens.toLocaleString("en-IN")} tok)`}
                      </span>
                      <span>
                        · Ops Saved: <strong style={{ color: "#15803d" }}>₹{ord.economics.net_ops_savings_inr.toFixed(2)}</strong>
                      </span>
                      {ord.economics.used_substitute && (
                        <span style={{ color: "#b45309", fontWeight: 600 }}>
                          · OOS Substitute Saved ₹{ord.economics.substitute_recovered_inr.toLocaleString("en-IN")}
                        </span>
                      )}
                    </div>
                  )}

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 8, fontSize: 12, color: "#94a3b8" }}>
                    <span>{ord.timestamp}</span>
                    <button
                      onClick={() => setExpandedOrder(isExpanded ? null : ord.order_id)}
                      style={{
                        background: "none",
                        border: "none",
                        color: "#0f766e",
                        fontWeight: 600,
                        fontSize: 12,
                        cursor: "pointer",
                      }}
                    >
                      {isExpanded ? "Hide Transcript" : "View Voice Transcript"}
                    </button>
                  </div>

                  {isExpanded && (
                    <div
                      style={{
                        marginTop: 8,
                        padding: "10px 12px",
                        background: "#f8fafc",
                        borderRadius: 8,
                        fontSize: 12,
                        color: "#334155",
                        border: "1px solid #e2e8f0",
                      }}
                    >
                      {ord.transcript || "No transcript recorded."}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Human Staff Handoff Queue */}
        <div style={{ background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 14, overflow: "hidden" }}>
          <div style={{ padding: "14px 18px", borderBottom: "1px solid #e2e8f0", fontWeight: 700, fontSize: 15 }}>
            Needs Staff Callback ({handoffs.length})
          </div>
          <div style={{ display: "flex", flexDirection: "column" }}>
            {handoffs.map((h) => (
              <div key={h.handoff_id} style={{ padding: "14px 18px", borderBottom: "1px solid #f1f5f9" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                  <strong style={{ color: "#b45309" }}>{h.handoff_id}</strong>
                  <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 999, background: "#fee2e2", color: "#991b1b", fontWeight: 600 }}>
                    Needs Staff
                  </span>
                </div>
                <div style={{ fontSize: 13, fontWeight: 600 }}>{h.shop_name}</div>
                <div style={{ fontSize: 13, color: "#475569", marginTop: 4 }}>{h.reason}</div>
                {h.transcript && (
                  <div style={{ fontSize: 12, color: "#64748b", marginTop: 6, fontStyle: "italic" }}>
                    {h.transcript}
                  </div>
                )}
                <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 6 }}>{h.timestamp}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
