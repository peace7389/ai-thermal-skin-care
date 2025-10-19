:root{
  --bg:#eef4ff; --fg:#0f172a; --muted:#8a93a5;
  --card:#ffffff; --line:#e9eef7; --accent:#6dd6ff;
}

html,body{height:100%}
body{
  margin:0; font-family:'Inter',system-ui,Segoe UI,Roboto,Helvetica,Arial;
  background: linear-gradient(180deg,#eaf2ff 0%,#f7fbff 40%, #ffffff 100%);
  color:var(--fg); display:flex; align-items:center; justify-content:center; padding:18px;
}

/* --- Lock overall app sizing --- */
.phone { width: 420px; max-width: 420px; }

/* Chips row stays same height */
.chips { min-height: 92px; }
.chip  { min-height: 72px; }

/* Gauge area fixed so numbers/status won't push it */
.gauge-wrap { min-height: 330px; }

/* Tiles: consistent card size/padding */
.tiles { padding: 12px 18px 14px 18px; }
.tile  { border-radius: 22px; padding: 16px; min-height: 120px; }

/* Inputs & buttons uniform (prevents iOS zoom/reflow on focus) */
input, select, button { font-size: 16px; }
.input-44, .btn-44 { height: 44px; line-height: 44px; }
.btn-44 { display: inline-flex; align-items: center; justify-content: center; }

/* Mode buttons in Cooling page */
.mode-grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
.btn-mode { height: 40px; border: 1px solid #e5e7eb; border-radius: 10px; background:#fff; }
.btn-mode.active { background:#e5f0ff; }

/* Reserve space for “Saved:” line so it doesn’t push content */
.status-line {
  min-height: 28px;          /* enough space for one line of “Saved” text */
  color: #6b7280;
  transition: opacity .25s ease;
  display: flex;
  align-items: center;
}

/* Chart area fixed height; Chart.js fills without changing layout */
.chart-card { height: 320px; }
.chart-card canvas { width: 100% !important; height: 260px !important; }

/* Bottom nav fixed height so labels don’t wrap */
.nav { height: 64px; }
.nav div span { white-space: nowrap; }

/* Prevent subtle shifts from scrollbar appearance */
html { overflow-y: scroll; }