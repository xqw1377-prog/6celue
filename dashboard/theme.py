"""
StarGold 赛博矿场色板 — 与 qidianyanzheng 决策终端对齐。
"""

from __future__ import annotations


class StarGold:
    """Dark gold cyber-mine color palette."""
    BG = "#0a0a0a"
    PANEL = "#121212"
    PANEL_BORDER = "#1e1e1e"
    PLOT = "#0e0e0e"
    GOLD = "#d4af37"
    GOLD_DIM = "#9a7b2c"
    TEXT = "#e8e4dc"
    MUTED = "#8a8580"
    RED = "#e74c3c"
    GREEN = "#2ecc71"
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
    "LINKUSDT": "#2a5ada",  # Chainlink blue
    "LTCUSDT": "#bfbbbb",   # Litecoin silver
    "TAOUSDT": "#6366f1",   # TAO indigo
    "AAVEUSDT": "#b6509e",  # AAVE purple
}


GLOBAL_CSS = """
<style>
    /* --- Global --- */
    .stApp {
        background-color: #0a0a0a;
    }
    .block-container {
        padding-top: 1rem;
        padding-bottom: 1rem;
    }

    /* --- Scrolling Ticker Bar --- */
    .ticker-wrap {
        width: 100%;
        overflow: hidden;
        background: linear-gradient(90deg, #0a0a0a, #121212, #0a0a0a);
        border-bottom: 1px solid #1e1e1e;
        padding: 10px 0;
        margin-bottom: 16px;
        position: relative;
        z-index: 100;
    }
    .ticker-wrap::before,
    .ticker-wrap::after {
        content: "";
        position: absolute;
        top: 0;
        bottom: 0;
        width: 40px;
        z-index: 2;
        pointer-events: none;
    }
    .ticker-wrap::before {
        left: 0;
        background: linear-gradient(90deg, #0a0a0a, transparent);
    }
    .ticker-wrap::after {
        right: 0;
        background: linear-gradient(90deg, transparent, #0a0a0a);
    }
    .ticker-track {
        display: flex;
        animation: ticker-scroll 30s linear infinite;
        width: max-content;
    }
    .ticker-track:hover {
        animation-play-state: paused;
    }
    @keyframes ticker-scroll {
        0% { transform: translateX(0); }
        100% { transform: translateX(-50%); }
    }
    .ticker-item {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        padding: 0 24px;
        font-family: 'Courier New', monospace;
        font-size: 0.88em;
        white-space: nowrap;
    }
    .ticker-item__symbol {
        font-weight: bold;
    }
    .ticker-item__price {
        color: #e8e4dc;
    }
    .ticker-item__change {
        font-weight: bold;
        font-size: 0.9em;
    }
    .ticker-item__change.up { color: #2ecc71; }
    .ticker-item__change.down { color: #e74c3c; }
    .ticker-item__change.flat { color: #8a8580; }
    .ticker-sep {
        color: #3d3528;
        padding: 0 4px;
    }

    /* --- Agent Card --- */
    .agent-card {
        background: #121212;
        border: 1px solid #3d3528;
        border-radius: 8px;
        padding: 16px;
        margin-bottom: 12px;
        transition: border-color 0.3s;
    }
    .agent-card:hover {
        border-color: #d4af37;
    }
    .agent-card__header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 10px;
    }
    .agent-card__symbol {
        font-size: 1.3em;
        font-weight: bold;
        color: #d4af37;
        font-family: 'Courier New', monospace;
    }
    .agent-card__status {
        font-size: 0.85em;
        padding: 3px 10px;
        border-radius: 12px;
        font-weight: bold;
    }
    .status-active { background: #1a3a1a; color: #2ecc71; border: 1px solid #2ecc71; }
    .status-cooldown { background: #3a2a1a; color: #f39c12; border: 1px solid #f39c12; }
    .status-waiting { background: #1a1a2a; color: #3498db; border: 1px solid #3498db; }
    .status-idle { background: #1a1a1a; color: #8a8580; border: 1px solid #8a8580; }

    .agent-card__metrics {
        display: grid;
        grid-template-columns: 1fr 1fr 1fr;
        gap: 8px;
    }
    .metric-box {
        background: #0e0e0e;
        border-radius: 6px;
        padding: 8px 10px;
        text-align: center;
    }
    .metric-box__label {
        font-size: 0.7em;
        color: #8a8580;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }
    .metric-box__value {
        font-size: 1.1em;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
        font-weight: bold;
    }
    .metric-box__value.positive { color: #2ecc71; }
    .metric-box__value.negative { color: #e74c3c; }
    .metric-box__value.gold { color: #d4af37; }

    /* --- Position Bar --- */
    .position-bar {
        background: #0e0e0e;
        border: 1px solid #1e1e1e;
        border-radius: 6px;
        padding: 8px 12px;
        margin-top: 8px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: 0.85em;
    }
    .position-bar__long { border-left: 3px solid #2ecc71; }
    .position-bar__short { border-left: 3px solid #e74c3c; }
    .position-bar__none { border-left: 3px solid #8a8580; }

    /* --- Summary Banner --- */
    .summary-banner {
        background: linear-gradient(135deg, #121212, #1a1510);
        border: 1px solid #3d3528;
        border-radius: 10px;
        padding: 20px;
        margin-bottom: 20px;
    }
    .summary-banner__title {
        font-size: 1.5em;
        color: #d4af37;
        font-weight: bold;
        margin-bottom: 12px;
        font-family: 'Courier New', monospace;
    }
    .summary-banner__grid {
        display: grid;
        grid-template-columns: repeat(6, 1fr);
        gap: 12px;
    }
    .summary-stat {
        text-align: center;
    }
    .summary-stat__value {
        font-size: 1.8em;
        font-weight: bold;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
    }
    .summary-stat__label {
        font-size: 0.75em;
        color: #8a8580;
        text-transform: uppercase;
    }

    /* --- Signal Table --- */
    .signal-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.85em;
    }
    .signal-table th {
        background: #121212;
        color: #d4af37;
        padding: 8px 12px;
        text-align: left;
        border-bottom: 2px solid #3d3528;
        font-weight: bold;
    }
    .signal-table td {
        padding: 6px 12px;
        border-bottom: 1px solid #1e1e1e;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
    }
    .signal-table tr:hover {
        background: #1a1a1a;
    }

    /* --- Trade History --- */
    .trade-win { color: #2ecc71; }
    .trade-loss { color: #e74c3c; }

    /* --- Section Header --- */
    .section-header {
        color: #d4af37;
        font-size: 1.2em;
        font-weight: bold;
        margin: 20px 0 12px 0;
        padding-bottom: 6px;
        border-bottom: 1px solid #3d3528;
        font-family: 'Courier New', monospace;
    }

    /* --- Omega Gauge --- */
    .omega-gauge {
        display: inline-block;
        width: 100%;
        height: 6px;
        background: #1e1e1e;
        border-radius: 3px;
        margin-top: 4px;
        overflow: hidden;
    }
    .omega-gauge__fill {
        height: 100%;
        border-radius: 3px;
        transition: width 0.5s ease;
    }
    .omega-low { background: linear-gradient(90deg, #3498db, #2ecc71); }
    .omega-mid { background: linear-gradient(90deg, #2ecc71, #f39c12); }
    .omega-high { background: linear-gradient(90deg, #f39c12, #e74c3c); }
    .omega-vacuum { background: linear-gradient(90deg, #e74c3c, #d4af37); }

    /* --- Per-Coin Detail Panel --- */
    .coin-detail-header {
        display: flex;
        align-items: center;
        gap: 12px;
        margin-bottom: 16px;
    }
    .coin-detail-header__symbol {
        font-size: 1.6em;
        font-weight: bold;
        font-family: 'Courier New', monospace;
    }
    .coin-detail-header__price {
        font-size: 1.3em;
        color: #e8e4dc;
        font-family: 'Courier New', monospace;
    }
    .coin-detail-grid {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 10px;
        margin-bottom: 16px;
    }
    .coin-metric {
        background: #0e0e0e;
        border: 1px solid #1e1e1e;
        border-radius: 8px;
        padding: 12px 14px;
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
        gap: 10px;
        margin-bottom: 16px;
    }
    .coin-pnl-card {
        background: #121212;
        border: 1px solid #1e1e1e;
        border-radius: 8px;
        padding: 14px;
        text-align: center;
    }
    .coin-pnl-card__label {
        font-size: 0.72em;
        color: #8a8580;
        text-transform: uppercase;
        margin-bottom: 6px;
    }
    .coin-pnl-card__value {
        font-size: 1.4em;
        font-weight: bold;
        font-family: 'Courier New', monospace;
    }
    .coin-tabs {
        display: flex;
        gap: 2px;
        margin-bottom: 12px;
        border-bottom: 2px solid #1e1e1e;
    }
    .coin-tab {
        padding: 8px 18px;
        font-size: 0.9em;
        color: #8a8580;
        font-family: 'Courier New', monospace;
        cursor: pointer;
        border-bottom: 2px solid transparent;
    }
    .coin-tab.active {
        color: #d4af37;
        border-bottom: 2px solid #d4af37;
    }
</style>
"""
