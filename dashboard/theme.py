"""
StarGold 赛博矿场色板 — 与 qidianyanzheng 决策终端对齐。
"""

from __future__ import annotations


class StarGold:
    """Dark gold cyber-mine color palette."""
    BG = "#0B0E11"
    PANEL = "#0F1318"
    PANEL_BORDER = "#1A1F26"
    PLOT = "#0B0E11"
    GOLD = "#C5A059"
    GOLD_DIM = "#9B7E3F"
    TEXT = "#E8E4DC"
    MUTED = "#8A8580"
    RED = "#FB7185"
    GREEN = "#34D399"
    BLUE = "#3498db"
    ORANGE = "#f39c12"
    PURPLE = "#9b59b6"
    CYAN = "#1abc9c"
    CARD_BORDER = "#3d3528"
    BORDER = CARD_BORDER  # alias for panels using generic border token


# Per-symbol accent colors for charts
SYMBOL_COLORS: dict[str, str] = {
    "BTCUSDT": "#f7931a",   # Bitcoin orange
    "ETHUSDT": "#627eea",   # Ethereum blue
    "SOLUSDT": "#14f195",   # Solana green
    "BNBUSDT": "#f3ba2f",   # BNB yellow
    "XRPUSDT": "#00aae4",   # XRP blue
    "DOGEUSDT": "#c2a633",  # Doge gold
    "ADAUSDT": "#0033ad",   # Cardano blue
    "DOTUSDT": "#e6007a",   # Polkadot pink
    "LINKUSDT": "#593695",  # Chainlink purple
    "LTCUSDT": "#3498db",   # Litecoin blue
    "TAOUSDT": "#7c3aed",   # TAO purple
    "AAVEUSDT": "#2ecc71",  # AAVE green
    "AVAXUSDT": "#e84142",  # Avalanche red
    "HYPEUSDT": "#ff4d6d",  # HYPE rose
    "ORDIUSDT": "#f97316",  # ORDI orange
    "TIAUSDT": "#22c55e",   # TIA green
    "ENAUSDT": "#06b6d4",   # ENA cyan
    "RENDERUSDT": "#8b5cf6",# RENDER violet
}


GLOBAL_CSS = """
<style>
    /* --- Type scale (one family, five sizes) --- */
    :root {
        --fs-xs: 10px;
        --fs-sm: 11px;
        --fs-md: 12px;
        --fs-lg: 13px;
        --fs-xl: 14px;
        --font-ui: Inter, system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif;
        --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace;
    }
    html { font-size: 12px !important; }
    /* 刷新/重跑时保持暗色底，避免白屏或整页发黑闪烁 */
    html, body, #root,
    [data-testid="stAppViewContainer"],
    [data-testid="stAppViewBlockContainer"],
    [data-testid="stMainBlockContainer"] {
        background-color: #0B0E11 !important;
    }
    .stApp {
        background-color: #0B0E11;
        font-family: var(--font-ui);
        font-size: var(--fs-md);
    }
    /* 隐藏 Streamlit 重跑时的状态遮罩（常见“暗一下”来源） */
    [data-testid="stStatusWidget"],
    div[data-testid="stSpinner"],
    .stApp [data-testid="stAppViewContainer"] > div:empty {
        opacity: 0 !important;
        visibility: hidden !important;
        pointer-events: none !important;
    }
    .block-container {
        padding-top: 0.15rem;
        padding-bottom: 0.15rem;
        padding-left: 0.25rem;
        padding-right: 0.25rem;
    }
    /* Vertical density only — do not touch font-size here */
    div[data-testid="stVerticalBlock"] {
        gap: 0.28rem !important;
    }
    div[data-testid="stHorizontalBlock"] {
        gap: 0.35rem !important;
        overflow: visible !important;
        align-items: flex-start !important;
    }
    /* Height-boxed cards inside columns must not clip siblings below. */
    div[data-testid="stColumn"],
    div[data-testid="stColumn"] > div {
        overflow: visible !important;
    }
    [data-testid="stExpander"] {
        margin-top: 0.15rem !important;
        margin-bottom: 0.15rem !important;
    }
    [data-testid="stElementToolbar"] {
        display: none !important;
    }
    /* Prevent markdown from collapsing KPI label onto value */
    [data-testid="stMarkdownContainer"] p {
        margin: 0 !important;
    }
    [data-testid="stMarkdownContainer"] .summary-stat,
    [data-testid="stMarkdownContainer"] .summary-stat__value,
    [data-testid="stMarkdownContainer"] .summary-stat__label {
        display: block !important;
        position: static !important;
        float: none !important;
    }
    
    body {
        font-size: var(--fs-md);
        font-family: var(--font-ui);
    }
    [data-testid="stAlert"] {
        font-size: var(--fs-md) !important;
    }
    [data-testid="stAlert"] p,
    [data-testid="stAlert"] [data-testid="stMarkdownContainer"] p {
        font-size: var(--fs-md) !important;
        line-height: 1.4 !important;
    }
    .stButton > button {
        font-size: var(--fs-sm) !important;
        min-height: 26px !important;
        padding: 4px 10px !important;
    }
    [data-testid="stCaptionContainer"],
    [data-testid="stCaptionContainer"] p {
        font-size: var(--fs-sm) !important;
    }
    /* Typography audit: labels/text ↑, numeric values ↓ (base stays 9px) */
    .ui-num,
    .summary-stat__value,
    .metric-box__value,
    .coin-metric__value,
    .coin-pnl-card__value,
    .ticker-price,
    .header-ticker-price {
        font-variant-numeric: tabular-nums;
        letter-spacing: -0.02em;
    }
    
    /* --- Sidebar --- */
    [data-testid="stSidebar"] {
        background-color: #000000 !important;
        border-right: 1px solid #3d3528;
    }
    [data-testid="stSidebarHeader"] {
        background-color: #000000 !important;
    }
    [data-testid="stSidebarContent"] {
        background-color: #000000 !important;
    }
    /* Sidebar text color */
    [data-testid="stSidebar"] * {
        color: #e8e4dc !important;
    }
    [data-testid="stSidebar"] .stTextInput input {
        color: #e8e4dc !important;
    }
    
    /* --- Main Header --- */
    [data-testid="stHeader"] {
        background-color: #000000 !important;
        border-bottom: 1px solid #3d3528 !important;
        box-shadow: none !important;
    }
    /* --- Header text color --- */
    [data-testid="stHeader"] * {
        color: #e8e4dc !important;
    }
    /* --- Price Ticker --- */
    .price-ticker {
        background: #080808;
        border: 1px solid #3d3528;
        border-radius: 8px;
        padding: 8px 16px;
        margin: 5px 0 10px 0;
        overflow: hidden;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.3);
        clear: both;
    }
    .ticker-content {
        display: flex;
        animation: scroll 30s linear infinite;
    }
    .ticker-content:hover {
        animation-play-state: paused;
    }
    .ticker-marquee {
        position: relative;
        overflow: hidden;
        flex: 1;
        min-width: 0;
    }
    .ticker-marquee::before,
    .ticker-marquee::after {
        content: "";
        position: absolute;
        top: 0;
        width: 48px;
        height: 100%;
        z-index: 2;
        pointer-events: none;
    }
    .ticker-marquee::before {
        left: 0;
        background: linear-gradient(90deg, #080808 0%, rgba(8, 8, 8, 0) 100%);
    }
    .ticker-marquee::after {
        right: 0;
        background: linear-gradient(270deg, #080808 0%, rgba(8, 8, 8, 0) 100%);
    }
    .ticker-track {
        display: flex;
        width: max-content;
        animation: ticker-marquee 32s linear infinite;
        will-change: transform;
    }
    .ticker-marquee:hover .ticker-track {
        animation-play-state: paused;
    }
    .ticker-item {
        display: flex;
        align-items: center;
        margin-right: 40px;
        min-width: 120px;
    }
    .ticker-symbol {
        font-weight: bold;
        font-family: var(--font-mono);
        margin-right: 10px;
        font-size: var(--fs-sm);
    }
    .ticker-price {
        color: #e8e4dc;
        font-family: var(--font-mono);
        font-size: var(--fs-sm);
    }
    @keyframes scroll {
        0% {
            transform: translateX(100%);
        }
        100% {
            transform: translateX(-100%);
        }
    }
    @keyframes ticker-marquee {
        0% {
            transform: translateX(0);
        }
        100% {
            transform: translateX(-50%);
        }
    }
    
    /* --- Agent Card (compact height) --- */
    /* Slot uses padding (not margin) so Streamlit flex gap cannot collapse the gap */
    .agent-card-slot {
        display: block;
        padding: 5px 2px !important;
        margin: 0 !important;
        box-sizing: border-box;
    }
    .agent-card {
        background: #0a0a0a;
        border: 1px solid #3d3528;
        border-radius: 4px;
        padding: 3px 5px;
        margin: 0 !important;
        transition: border-color 0.2s ease, box-shadow 0.2s ease;
        box-shadow: none;
        height: auto;
        min-height: 52px;
        font-size: 8px !important;
        box-sizing: border-box;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        gap: 2px;
        overflow: visible;
    }
    .agent-card:hover {
        border-color: #d4af37;
        box-shadow: 0 2px 8px rgba(212, 175, 55, 0.12);
        transform: none;
    }
    .agent-card__header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 0;
        flex-shrink: 0;
        line-height: 1.25;
    }
    .agent-card__signal {
        font-size: 8px !important;
        font-weight: 700;
        line-height: 1.2;
    }
    .agent-card__omega {
        display: flex;
        align-items: center;
        gap: 5px;
        padding: 1px 0;
        flex-shrink: 0;
        line-height: 1.2;
        font-size: 8px !important;
    }
    .agent-card__omega-val {
        font-size: 8px !important;
        font-weight: 700;
        color: #C5A059;
        font-family: var(--font-mono);
    }
    .agent-card__pos {
        font-size: 8px !important;
        padding: 1px 0;
        line-height: 1.25;
        flex-shrink: 0;
    }
    .agent-card__hermes {
        display: flex;
        justify-content: space-between;
        align-items: center;
        color: #8A8580;
        font-size: 8px !important;
        line-height: 1.2;
        font-family: var(--font-mono);
    }
    .agent-card__symbol {
        font-size: 9px !important;
        font-weight: bold;
        color: #d4af37;
        font-family: var(--font-ui);
    }
    .agent-card__status {
        font-size: 8px !important;
        padding: 2px 6px;
        border-radius: 8px;
        font-weight: bold;
        transition: all 0.3s ease;
    }
    .status-active { background: #1a3a1a; color: #2ecc71; border: 1px solid #2ecc71; }
    .status-cooldown { background: #3a2a1a; color: #f39c12; border: 1px solid #f39c12; }
    .status-waiting { background: #1a1a2a; color: #3498db; border: 1px solid #3498db; }
    .status-idle { background: #1a1a1a; color: #8a8580; border: 1px solid #8a8580; }

    .agent-card__metrics {
        display: grid;
        grid-template-columns: 1fr 1fr 1fr;
        gap: 2px;
    }
    .metric-box {
        background: #080808;
        border: 1px solid #1e1e1e;
        border-radius: 3px;
        padding: 1px 3px;
        text-align: center;
        transition: all 0.3s ease;
    }
    .metric-box:hover {
        border-color: #d4af37;
        background: #121212;
    }
    .metric-box__label {
        font-size: var(--fs-xs);
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.3px;
    }
    .metric-box__value {
        font-size: var(--fs-sm);
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        font-weight: bold;
    }
    .metric-box__value.positive { color: #2ecc71; }
    .metric-box__value.negative { color: #e74c3c; }
    .metric-box__value.gold { color: #d4af37; }

    /* --- Position Bar --- */
    .position-bar {
        background: #080808;
        border: 1px solid #1e1e1e;
        border-radius: 4px;
        padding: 3px 6px;
        margin-top: 3px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: var(--fs-sm);
        transition: all 0.3s ease;
        gap: 4px;
        flex-wrap: wrap;
    }
    .position-bar:hover {
        border-color: #d4af37;
    }
    .position-bar__long { border-left: 3px solid #2ecc71; }
    .position-bar__short { border-left: 3px solid #e74c3c; }
    .position-bar__none { border-left: 3px solid #8a8580; }

    /* --- Long KPI cards (业绩 / 账户 / 资金池) — compact --- */
    .kpi-card,
    .summary-banner,
    .balance-banner {
        background: linear-gradient(135deg, #0c1014, #10161c);
        border: 1px solid #3d3528;
        border-radius: 6px;
        padding: 4px 8px 5px;
        margin: 0 0 4px 0;
        box-shadow: none;
        overflow: visible;
        width: 100%;
        box-sizing: border-box;
    }
    .kpi-card:hover,
    .summary-banner:hover,
    .balance-banner:hover {
        border-color: rgba(197,160,89,0.55);
    }
    .kpi-card__head,
    .summary-banner__title {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        flex-wrap: wrap;
        font-size: 0.92em;
        color: #d4af37;
        font-weight: 700;
        margin: 0 0 3px 0;
        padding-bottom: 2px;
        border-bottom: 1px solid rgba(61, 53, 40, 0.9);
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
        line-height: 1.15;
    }
    .kpi-card__meta {
        font-size: 0.72em;
        font-weight: 500;
        color: #8a8580;
        font-family: 'JetBrains Mono', ui-monospace, monospace;
    }
    .kpi-card__note {
        color: #8a8580;
        font-size: 0.76em;
        line-height: 1.2;
        margin: 0 0 4px 0;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .kpi-card__grid,
    .summary-banner__grid {
        display: grid;
        gap: 2px 6px;
        align-items: start;
        width: 100%;
    }
    .kpi-card__grid.cols-7,
    .summary-banner__grid {
        grid-template-columns: repeat(7, minmax(0, 1fr));
    }
    .kpi-card__grid.cols-4,
    .summary-banner__grid.dense-4 {
        grid-template-columns: repeat(4, minmax(0, 1fr));
    }
    .kpi-card__grid.cols-5 {
        grid-template-columns: repeat(5, minmax(0, 1fr));
    }
    .summary-banner__grid.dense-6 {
        grid-template-columns: repeat(6, minmax(0, 1fr));
    }
    .summary-stat {
        text-align: center;
        transition: none;
        padding: 1px 2px;
        min-width: 0;
        overflow: visible;
    }
    .summary-stat:hover { transform: none; }
    .summary-stat__value {
        display: block;
        font-size: var(--fs-md);
        font-weight: bold;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        line-height: 1.15;
        margin: 0 0 2px 0;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .summary-stat__label {
        display: block;
        font-size: var(--fs-xs);
        color: #a8a29a;
        text-transform: none;
        letter-spacing: 0.1px;
        line-height: 1.15;
        margin: 0;
        word-break: break-word;
    }
    @media (max-width: 1200px) {
        .kpi-card__grid.cols-7,
        .summary-banner__grid {
            grid-template-columns: repeat(4, minmax(0, 1fr));
        }
    }

    /* --- Signal Table --- */
    .signal-table {
        width: 100%;
        border-collapse: collapse;
        font-size: var(--fs-sm);
        background: #080808;
        border: 2px solid #3d3528;
        border-radius: 8px;
        overflow: hidden;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.3);
    }
    .signal-table th {
        background: #0a0a0a;
        color: #d4af37;
        padding: 10px 12px;
        text-align: left;
        border-bottom: 2px solid #3d3528;
        font-weight: bold;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
        font-size: var(--fs-sm);
    }
    .signal-table td {
        padding: 8px 12px;
        border-bottom: 1px solid #3d3528;
        color: #e8e4dc;
        font-family: var(--font-mono);
        font-size: var(--fs-sm);
        transition: all 0.2s ease;
    }
    .signal-table tr:hover {
        background: #121212;
        transform: scale(1.01);
    }
    .signal-table tr:last-child td {
        border-bottom: none;
    }

    .signal-table.compact,
    table.hermes-audit-table {
        font-size: 9px !important;
    }
    .signal-table.compact th,
    .signal-table.compact td,
    table.hermes-audit-table th,
    table.hermes-audit-table td {
        font-size: 9px !important;
        padding: 2px 4px !important;
        white-space: nowrap;
        line-height: 1.25;
    }
    .signal-table.compact tr:hover,
    table.hermes-audit-table tr:hover {
        transform: none;
    }

    /* --- Trade History --- */
    .trade-win { color: #2ecc71; }
    .trade-loss { color: #e74c3c; }
    .trade-open { color: #f39c12; }

    /* --- Section Header --- */
    .section-header {
        color: #d4af37;
        font-size: var(--fs-lg);
        font-weight: bold;
        margin: 4px 0 3px 0;
        padding-bottom: 2px;
        border-bottom: 1px solid #3d3528;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
        text-shadow: none;
        line-height: 1.2;
    }
    .section-subheader {
        color: #8a8580;
        font-size: var(--fs-sm);
        margin: 0 0 3px 0;
        line-height: 1.2;
    }

    .fixed-panel {
        height: calc(100vh - 420px);
        min-height: 160px;
        max-height: 320px;
        overflow: auto;
        border: 1px solid rgba(61,53,40,0.9);
        border-radius: 6px;
        padding: 4px 6px;
        background: rgba(10,10,10,0.30);
    }

    /* 交易链 Hermes：全宽、双栏网格，避免整列挤在窄条里 */
    .perf-console-panel,
    .hermes-console-panel {
        font-size: 9px;
    }
    .perf-console-panel .section-header,
    .hermes-console-panel .section-header {
        font-size: 11px;
        margin: 2px 0 2px 0;
        padding-bottom: 2px;
    }
    .perf-console-panel .section-subheader {
        font-size: 9px;
        margin: 0 0 4px 0;
    }
    .hermes-console-panel {
        width: 100%;
        box-sizing: border-box;
        border: 1px solid rgba(61, 53, 40, 0.9);
        border-radius: 8px;
        padding: 6px 8px 8px;
        background: rgba(10, 10, 10, 0.35);
        min-height: 0;
    }
    .hermes-audit-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 460px), 1fr));
        gap: 14px;
        width: 100%;
        align-items: stretch;
        margin-top: 4px;
    }
    .hermes-audit-card {
        min-width: 0;
        display: flex;
        flex-direction: column;
        border: 1px solid rgba(61, 53, 40, 0.65);
        border-radius: 10px;
        padding: 10px 10px 8px;
        background: rgba(8, 8, 8, 0.55);
    }
    .hermes-audit-card .hermes-audit-scroll {
        flex: 1;
        min-height: 220px;
        max-height: min(52vh, 560px);
        overflow: auto;
        margin-top: 6px;
    }
    table.hermes-audit-table {
        width: 100%;
        table-layout: fixed;
        font-size: 9px;
    }
    table.hermes-audit-table th,
    table.hermes-audit-table td {
        vertical-align: top;
        word-wrap: break-word;
        overflow-wrap: anywhere;
    }
    table.hermes-audit-table th:nth-child(1),
    table.hermes-audit-table td:nth-child(1) { width: 15%; }
    table.hermes-audit-table th:nth-child(2),
    table.hermes-audit-table td:nth-child(2) { width: 12%; }
    table.hermes-audit-table th:nth-child(3),
    table.hermes-audit-table td:nth-child(3) { width: 7%; }
    table.hermes-audit-table th:nth-child(4),
    table.hermes-audit-table td:nth-child(4) { width: 9%; }
    table.hermes-audit-table th:nth-child(5),
    table.hermes-audit-table td:nth-child(5) { width: 7%; }
    table.hermes-audit-table th:nth-child(6),
    table.hermes-audit-table td:nth-child(6) { width: 14%; }
    table.hermes-audit-table th:nth-child(7),
    table.hermes-audit-table td:nth-child(7) { width: 36%; }

    /* --- Omega Gauge --- */
    .omega-gauge {
        display: inline-block;
        width: 100%;
        height: 4px;
        background: #1e1e1e;
        border-radius: 2px;
        margin-top: 0;
        overflow: hidden;
        box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.45);
    }
    .omega-gauge__fill {
        height: 100%;
        border-radius: 4px;
        transition: width 0.5s ease, background 0.5s ease;
        box-shadow: 0 0 10px rgba(255, 255, 255, 0.1);
    }
    .omega-silent { background: linear-gradient(90deg, #8a8580, #6a6560); }
    .omega-normal { background: linear-gradient(90deg, #f39c12, #e67e22); }
    .omega-warmup { background: linear-gradient(90deg, #3498db, #2980b9); }
    .omega-trigger { 
        background: linear-gradient(90deg, #ff00ff, #cc00cc);
        box-shadow: 0 0 15px rgba(255, 0, 255, 0.6);
    }

    /* --- Per-Coin Detail Panel --- */
    .coin-detail-header {
        display: flex;
        align-items: center;
        gap: 12px;
        margin-bottom: 18px;
        padding-bottom: 12px;
        border-bottom: 1px solid #3d3528;
    }
    .coin-detail-header__symbol {
        font-size: var(--fs-xl);
        font-weight: bold;
        font-family: 'Courier New', monospace;
        text-shadow: 0 0 10px rgba(212, 175, 55, 0.3);
    }
    .coin-detail-header__price {
        font-size: var(--fs-lg);
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        text-shadow: 0 0 5px rgba(232, 228, 220, 0.2);
    }
    .coin-detail-grid {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 12px;
        margin-bottom: 18px;
    }
    .coin-metric {
        background: #080808;
        border: 1px solid #1e1e1e;
        border-radius: 8px;
        padding: 14px 16px;
        transition: all 0.3s ease;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.3);
    }
    .coin-metric:hover {
        border-color: #d4af37;
        box-shadow: 0 4px 12px rgba(212, 175, 55, 0.15);
        transform: translateY(-2px);
    }
    .coin-metric__label {
        font-size: var(--fs-xs);
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.3px;
        margin-bottom: 4px;
    }
    .coin-metric__value {
        font-size: var(--fs-md);
        font-weight: bold;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
    }
    .coin-metric__sub {
        font-size: var(--fs-xs);
        color: #8a8580;
        margin-top: 2px;
    }
    .coin-pnl-row {
        display: grid;
        grid-template-columns: repeat(5, 1fr);
        gap: 12px;
        margin-bottom: 18px;
    }
    .coin-pnl-card {
        background: #0a0a0a;
        border: 1px solid #3d3528;
        border-radius: 8px;
        padding: 16px;
        text-align: center;
        transition: all 0.3s ease;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.3);
    }
    .coin-pnl-card:hover {
        border-color: #d4af37;
        box-shadow: 0 4px 12px rgba(212, 175, 55, 0.15);
        transform: translateY(-2px);
    }
    .coin-pnl-card__label {
        font-size: var(--fs-xs);
        color: #8a8580;
        text-transform: uppercase;
        margin-bottom: 8px;
        letter-spacing: 0.3px;
    }
    .coin-pnl-card__value {
        font-size: var(--fs-lg);
        font-weight: bold;
        font-family: 'Courier New', monospace;
        text-shadow: 0 0 5px rgba(232, 228, 220, 0.2);
    }
    .coin-tabs {
        display: flex;
        gap: 2px;
        margin-bottom: 14px;
        border-bottom: 2px solid #1e1e1e;
    }
    .coin-tab {
        padding: 10px 20px;
        font-size: 0.9em;
        color: #8a8580;
        font-family: 'Courier New', monospace;
        cursor: pointer;
        border-bottom: 2px solid transparent;
        transition: all 0.3s ease;
    }
    .coin-tab:hover {
        color: #d4af37;
    }
    .coin-tab.active {
        color: #d4af37;
        border-bottom: 2px solid #d4af37;
    }
    
    /* --- Plotly Charts --- */
    .plotly-graph-div {
        border-radius: 8px !important;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5) !important;
    }
    
    /* --- Selectbox and Inputs --- */
    /* Make selectbox match other UI elements: black background, gold border */
    div[data-testid="stSelectbox"],
    div[data-testid="stSelectbox"] *,
    div[class*="stSelectbox"],
    div[class*="stSelectbox"] *,
    [data-testid="stSelectbox"],
    [data-testid="stSelectbox"] * {
        background-color: #0a0a0a !important;
    }
    
    /* Base selectbox container - same as agent cards */
    div[data-testid="stSelectbox"] {
        background-color: #0a0a0a !important;
    }
    div[data-testid="stSelectbox"] > div {
        background-color: #0a0a0a !important;
        border: 2px solid #3d3528 !important;
        border-radius: 6px !important;
    }
    div[data-testid="stSelectbox"] > div > div {
        background-color: #0a0a0a !important;
    }
    div[data-testid="stSelectbox"] > div > div > div {
        background-color: #0a0a0a !important;
    }
    
    /* Base web select components */
    [data-baseweb="select"] {
        background-color: #0a0a0a !important;
        border: 2px solid #3d3528 !important;
        border-radius: 6px !important;
    }
    [data-baseweb="select"] > div {
        background-color: #0a0a0a !important;
    }
    [data-baseweb="select"] div {
        background-color: #0a0a0a !important;
    }
    [data-baseweb="select"] input {
        background-color: #0a0a0a !important;
        color: #e8e4dc !important;
    }
    [data-baseweb="select"] svg {
        color: #d4af37 !important;
    }
    
    /* Dropdown list */
    div[role="listbox"] {
        background-color: #0a0a0a !important;
        border: 2px solid #3d3528 !important;
        border-radius: 6px !important;
    }
    div[role="option"] {
        background-color: #0a0a0a !important;
        color: #e8e4dc !important;
    }
    div[role="option"]:hover {
        background-color: #121212 !important;
        color: #d4af37 !important;
    }
    
    /* General selectbox style override - make sure NOTHING is white */
    .stSelectbox * {
        background-color: #0a0a0a !important;
    }
    .stSelectbox div {
        background-color: #0a0a0a !important;
    }
    .stSelectbox input {
        background-color: #0a0a0a !important;
        color: #e8e4dc !important;
    }
    
    /* Catch-all for any remaining white elements */
    div[class*="stSelectbox"] {
        background-color: #0a0a0a !important;
    }
    div[class*="stSelectbox"] div {
        background-color: #0a0a0a !important;
    }
    div[class*="stSelectbox"] div div {
        background-color: #0a0a0a !important;
    }
    div[class*="stSelectbox"] div div div {
        background-color: #0a0a0a !important;
    }
    
    /* Target the specific selectbox elements that might still be white */
    .stSelectbox [data-testid="stSelectbox"] > div:first-child {
        background-color: #0a0a0a !important;
        border: 2px solid #3d3528 !important;
        border-radius: 6px !important;
    }
    
    /* --- Engine status + trend progress --- */
    .eng-card { padding-bottom: 7px !important; }
    .eng-top {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
        margin: 2px 0 4px 0;
    }
    .eng-mode {
        font-size: 11px;
        font-weight: 700;
        letter-spacing: 0.2px;
        color: #6b6560;
        border: 1px solid #2a2620;
        background: #0c1014;
        border-radius: 999px;
        padding: 2px 10px;
        font-family: 'Microsoft YaHei', sans-serif;
    }
    .eng-mode.on {
        color: #c5a059;
        border-color: rgba(197,160,89,0.75);
        background: rgba(197,160,89,0.10);
        box-shadow: 0 0 0 1px rgba(197,160,89,0.12);
    }
    .eng-mode.on.trend {
        color: #67e8f9;
        border-color: rgba(34,211,238,0.7);
        background: rgba(34,211,238,0.10);
        box-shadow: 0 0 0 1px rgba(34,211,238,0.12);
    }
    .eng-mode.on.warn {
        color: #fbbf24;
        border-color: rgba(245,158,11,0.75);
        background: rgba(245,158,11,0.10);
    }
    .eng-pills { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
    .eng-pill {
        font-size: 10px;
        color: #e8e4dc;
        border: 1px solid #2f2a24;
        border-radius: 4px;
        padding: 1px 6px;
        font-family: 'JetBrains Mono', ui-monospace, monospace;
        line-height: 1.4;
    }
    .eng-pill.dim { color: #8a8580; }
    .eng-hint, .eng-ev {
        color: #8a8580;
        font-size: 10px;
        line-height: 1.35;
        margin: 0 0 5px 0;
        font-family: 'Microsoft YaHei', sans-serif;
    }
    .eng-ev { color: #a8a29a; font-family: 'JetBrains Mono', ui-monospace, monospace; }
    .eng-rail {
        display: flex;
        align-items: flex-start;
        margin: 4px 0 6px 0;
        width: 100%;
    }
    .eng-node {
        display: flex;
        flex-direction: column;
        align-items: center;
        min-width: 36px;
        flex: 0 0 auto;
    }
    .eng-node i {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: #2a2620;
        border: 1px solid #3d3528;
        display: block;
        margin-bottom: 3px;
    }
    .eng-node b {
        font-size: 9px;
        font-weight: 500;
        color: #6b6560;
        font-family: 'Microsoft YaHei', sans-serif;
        white-space: nowrap;
    }
    .eng-node.done i { background: #c5a059; border-color: #c5a059; }
    .eng-node.done b { color: #c5a059; }
    .eng-node.now i {
        background: #22d3ee;
        border-color: #67e8f9;
        box-shadow: 0 0 8px rgba(34,211,238,0.55);
        width: 10px;
        height: 10px;
    }
    .eng-node.now b { color: #67e8f9; font-weight: 700; }
    .eng-node.idle i { background: #1a1f26; }
    .eng-line {
        flex: 1 1 8px;
        height: 1px;
        background: #2a2620;
        margin: 4px 3px 0 3px;
        min-width: 8px;
    }
    .eng-line.done { background: #9b7e3f; }
    .eng-budget-wrap { margin-top: 2px; }
    .eng-budget-meta {
        display: flex;
        justify-content: space-between;
        gap: 8px;
        font-size: 10px;
        color: #a8a29a;
        margin-bottom: 3px;
        font-family: 'Microsoft YaHei', sans-serif;
    }
    .eng-budget {
        position: relative;
        height: 9px;
        background: #12171c;
        border: 1px solid #2a2620;
        border-radius: 999px;
        overflow: visible;
        margin: 0 0 10px 0;
    }
    .eng-budget__fill {
        position: absolute;
        left: 0; top: 0; bottom: 0;
        background: linear-gradient(90deg, #0e7490, #22d3ee);
        border-radius: 999px;
        z-index: 1;
    }
    .eng-budget__ghost {
        position: absolute;
        left: 0; top: 0; bottom: 0;
        background: repeating-linear-gradient(
            90deg,
            rgba(34,211,238,0.22) 0 6px,
            rgba(34,211,238,0.06) 6px 10px
        );
        border-radius: 999px;
        z-index: 0;
    }
    .eng-budget__tick {
        position: absolute;
        top: -2px;
        width: 1px;
        height: 13px;
        background: #5b5348;
        z-index: 2;
    }
    .eng-budget__tick.last { margin-left: -1px; }
    .eng-budget__lab {
        position: absolute;
        top: 12px;
        transform: translateX(-50%);
        font-size: 9px;
        color: #6b6560;
        font-family: 'JetBrains Mono', ui-monospace, monospace;
    }
    .eng-budget__lab.last { transform: translateX(-100%); }
    .eng-coins { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 2px; }
    .eng-coin {
        font-size: 10px;
        color: #e8e4dc;
        background: #161b21;
        border: 1px solid #2f2a24;
        border-radius: 4px;
        padding: 0 6px;
        font-family: 'JetBrains Mono', ui-monospace, monospace;
    }
    .eng-coin.dim { color: #6b6560; }
    .eng-chip {
        display: inline-block;
        margin-left: 8px;
        padding: 0 6px;
        border: 1px solid;
        border-radius: 8px;
        font-size: 10px;
        font-weight: 700;
        line-height: 1.5;
        vertical-align: middle;
    }

    /* --- Custom Scrollbar --- */
    ::-webkit-scrollbar {
        width: 8px;
        height: 8px;
    }
    ::-webkit-scrollbar-track {
        background: #080808;
    }
    ::-webkit-scrollbar-thumb {
        background: #3d3528;
        border-radius: 4px;
    }
    ::-webkit-scrollbar-thumb:hover {
        background: #d4af37;
    }

    .btc-tape-card { padding-bottom: 4px !important; margin-bottom: 2px !important; }
    .btc-tape-last { margin: 2px 0 0 0; font-size: 1.05em; line-height: 1.2; }
    .btc-tape-price { font-family: 'JetBrains Mono', ui-monospace, monospace; font-weight: 800; letter-spacing: 0.2px; }
</style>
"""
