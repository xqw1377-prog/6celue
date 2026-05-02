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
    /* --- Global --- */
    .stApp {
        background-color: #0B0E11;
        font-family: Inter, system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif;
    }
    .block-container {
        padding-top: 0.25rem;
        padding-bottom: 0.25rem;
        padding-left: 0.25rem;
        padding-right: 0.25rem;
    }
    
    /* --- Font Sizes --- */
    body {
        font-size: 13px;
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
        font-family: 'Courier New', monospace;
        margin-right: 10px;
        font-size: 1em;
    }
    .ticker-price {
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        font-size: 1em;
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
    
    /* --- Agent Card --- */
    .agent-card {
        background: #0a0a0a;
        border: 1px solid #3d3528;
        border-radius: 4px;
        padding: 6px;
        margin-bottom: 3px;
        transition: all 0.3s ease;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.3);
        height: 128px;
        box-sizing: border-box;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
    }
    .agent-card:hover {
        border-color: #d4af37;
        box-shadow: 0 4px 12px rgba(212, 175, 55, 0.15);
        transform: translateY(-1px);
    }
    .agent-card__header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 3px;
    }
    .agent-card__symbol {
        font-size: 0.85em;
        font-weight: bold;
        color: #d4af37;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
    }
    .agent-card__status {
        font-size: 0.65em;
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
        padding: 3px 4px;
        text-align: center;
        transition: all 0.3s ease;
    }
    .metric-box:hover {
        border-color: #d4af37;
        background: #121212;
    }
    .metric-box__label {
        font-size: 0.5em;
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }
    .metric-box__value {
        font-size: 0.9em;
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
        padding: 6px 8px;
        margin-top: 6px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: 0.68em;
        transition: all 0.3s ease;
        gap: 6px;
        flex-wrap: wrap;
    }
    .position-bar:hover {
        border-color: #d4af37;
    }
    .position-bar__long { border-left: 3px solid #2ecc71; }
    .position-bar__short { border-left: 3px solid #e74c3c; }
    .position-bar__none { border-left: 3px solid #8a8580; }

    /* --- Summary Banner --- */
    .summary-banner {
        background: linear-gradient(135deg, #0a0a0a, #121212);
        border: 1px solid #3d3528;
        border-radius: 8px;
        padding: 8px;
        margin-bottom: 6px;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5);
        transition: all 0.3s ease;
    }
    .summary-banner:hover {
        box-shadow: 0 6px 16px rgba(212, 175, 55, 0.1);
    }
    .summary-banner__title {
        font-size: 1.0em;
        color: #d4af37;
        font-weight: bold;
        margin-bottom: 6px;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
        text-shadow: 0 0 10px rgba(212, 175, 55, 0.3);
    }
    .summary-banner__grid {
        display: grid;
        grid-template-columns: repeat(7, 1fr);
        gap: 6px;
    }
    .summary-stat {
        text-align: center;
        transition: all 0.3s ease;
    }
    .summary-stat:hover {
        transform: scale(1.02);
    }
    .summary-stat__value {
        font-size: 1.3em;
        font-weight: bold;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        text-shadow: 0 0 5px rgba(232, 228, 220, 0.2);
    }
    .summary-stat__label {
        font-size: 0.65em;
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }

    /* --- Signal Table --- */
    .signal-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.85em;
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
        font-family: 'Courier New', monospace;
    }
    .signal-table td {
        padding: 8px 12px;
        border-bottom: 1px solid #3d3528;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        transition: all 0.2s ease;
    }
    .signal-table tr:hover {
        background: #121212;
        transform: scale(1.01);
    }
    .signal-table tr:last-child td {
        border-bottom: none;
    }

    /* --- Trade History --- */
    .trade-win { color: #2ecc71; }
    .trade-loss { color: #e74c3c; }
    .trade-open { color: #f39c12; }

    /* --- Section Header --- */
    .section-header {
        color: #d4af37;
        font-size: 1.0em;
        font-weight: bold;
        margin: 15px 0 8px 0;
        padding-bottom: 4px;
        border-bottom: 1px solid #3d3528;
        font-family: 'Microsoft YaHei', 'Courier New', monospace;
        text-shadow: 0 0 8px rgba(212, 175, 55, 0.2);
    }

    .fixed-panel {
        height: calc(100vh - 420px);
        min-height: 520px;
        max-height: 740px;
        overflow: auto;
        border: 1px solid rgba(61,53,40,0.9);
        border-radius: 10px;
        padding: 10px 10px;
        background: rgba(10,10,10,0.30);
    }

    /* 交易链 Hermes：全宽、双栏网格，避免整列挤在窄条里 */
    .hermes-console-panel {
        width: 100%;
        box-sizing: border-box;
        border: 1px solid rgba(61, 53, 40, 0.9);
        border-radius: 12px;
        padding: 12px 14px 14px;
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
        height: 8px;
        background: #1e1e1e;
        border-radius: 4px;
        margin-top: 6px;
        overflow: hidden;
        box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.5);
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
        font-size: 1.6em;
        font-weight: bold;
        font-family: 'Courier New', monospace;
        text-shadow: 0 0 10px rgba(212, 175, 55, 0.3);
    }
    .coin-detail-header__price {
        font-size: 1.3em;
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
        font-size: 0.7em;
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.5px;
        margin-bottom: 4px;
    }
    .coin-metric__value {
        font-size: 1.2em;
        font-weight: bold;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
    }
    .coin-metric__sub {
        font-size: 0.75em;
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
        font-size: 0.72em;
        color: #8a8580;
        text-transform: uppercase;
        margin-bottom: 8px;
        letter-spacing: 0.5px;
    }
    .coin-pnl-card__value {
        font-size: 1.4em;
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
</style>
"""
