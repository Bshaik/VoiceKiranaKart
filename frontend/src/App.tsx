import { Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import DashboardPage from "./pages/DashboardPage";
import OrderPage from "./pages/OrderPage";

export default function App() {
  const location = useLocation();

  return (
    <div style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      <header
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "12px 24px",
          background: "#0f766e",
          color: "#ffffff",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <strong style={{ fontSize: 17 }}>KiranaKart Voice</strong>
          <span style={{ fontSize: 12, opacity: 0.85 }}>
            Gemini Live + ADK Wholesale Desk
          </span>
        </div>
        <nav style={{ display: "flex", gap: 8 }}>
          <Link
            to="/order"
            style={{
              color: "#ffffff",
              textDecoration: "none",
              fontWeight: 600,
              fontSize: 13,
              padding: "6px 14px",
              borderRadius: 999,
              background: location.pathname.startsWith("/order")
                ? "rgba(255,255,255,0.22)"
                : "transparent",
            }}
          >
            Retailer Voice
          </Link>
          <Link
            to="/dashboard"
            style={{
              color: "#ffffff",
              textDecoration: "none",
              fontWeight: 600,
              fontSize: 13,
              padding: "6px 14px",
              borderRadius: 999,
              background: location.pathname.startsWith("/dashboard")
                ? "rgba(255,255,255,0.22)"
                : "transparent",
            }}
          >
            Distributor Dashboard
          </Link>
        </nav>
      </header>
      <main style={{ flex: 1, padding: "20px 24px" }}>
        <Routes>
          <Route path="/" element={<Navigate to="/order" replace />} />
          <Route path="/order" element={<OrderPage />} />
          <Route path="/dashboard" element={<DashboardPage />} />
        </Routes>
      </main>
    </div>
  );
}
