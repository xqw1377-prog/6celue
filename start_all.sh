#!/usr/bin/env bash
# ============================================================
# 6celue 一键启动脚本 — 12币种交易系统 + 看板 + 健康检查
# ============================================================
# 用法:
#   chmod +x start_all.sh
#   ./start_all.sh           # dry-run 模式
#   ./start_all.sh --live    # 实盘模式
#   ./start_all.sh --stop    # 停止所有进程
#   ./start_all.sh --status  # 查看健康状态
# ============================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── 配置 ──────────────────────────────────────────────────────
LOG_DIR="$SCRIPT_DIR/logs"
PID_DIR="$SCRIPT_DIR/.pids"
ENV_FILE="$SCRIPT_DIR/.env"
DASHBOARD_PORT=8501
RANKING_PORT=5183

# 12 币种
SYMBOLS=(
    BTCUSDT ETHUSDT SOLUSDT BNBUSDT XRPUSDT DOGEUSDT
    ADAUSDT DOTUSDT LINKUSDT LTCUSDT TAOUSDT AAVEUSDT
)

# ── 颜色 ──────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
log_error() { echo -e "${RED}[ERROR]${NC} $*"; }

# ── 前置检查 ──────────────────────────────────────────────────
preflight_check() {
    log_info "前置检查..."

    # Python
    if ! command -v python3 &>/dev/null; then
        log_error "python3 未找到"
        exit 1
    fi
    log_info "  Python: $(python3 --version)"

    # .env 文件
    if [[ ! -f "$ENV_FILE" ]]; then
        if [[ -f "$SCRIPT_DIR/.env.example" ]]; then
            log_warn "  .env 不存在，从 .env.example 复制..."
            cp "$SCRIPT_DIR/.env.example" "$ENV_FILE"
            log_warn "  请编辑 .env 填入你的 Binance API Key"
        else
            log_error "  .env 和 .env.example 都不存在"
            exit 1
        fi
    else
        log_info "  .env: 已找到"
    fi

    # 检查 API Key 是否是占位符
    source "$ENV_FILE" 2>/dev/null || true
    if [[ -z "${BINANCE_API_KEY:-}" ]] || [[ "$BINANCE_API_KEY" == "your_api_key_here" ]]; then
        log_warn "  BINANCE_API_KEY 未设置或为占位符"
        if [[ "${1:-}" == "--live" ]]; then
            log_error "  实盘模式需要有效的 API Key！请编辑 .env"
            exit 1
        fi
    else
        log_info "  BINANCE_API_KEY: 已配置 (${BINANCE_API_KEY:0:8}...)"
    fi

    # 检查端口占用
    for port in $DASHBOARD_PORT $RANKING_PORT; do
        if lsof -i :$port &>/dev/null; then
            log_warn "  端口 $port 已被占用"
            local pid=$(lsof -t -i :$port 2>/dev/null | head -1)
            if [[ -n "$pid" ]]; then
                log_warn "  占用进程 PID=$pid ($(ps -p $pid -o comm= 2>/dev/null || echo 'unknown'))"
            fi
        else
            log_info "  端口 $port: 空闲"
        fi
    done

    # 检查依赖
    python3 -c "import streamlit, dotenv" 2>/dev/null || {
        log_warn "  缺少依赖，安装中..."
        pip install -r requirements.txt -q
    }

    # 创建目录
    mkdir -p "$LOG_DIR" "$PID_DIR" data data/dashboard_state

    log_info "前置检查完成 ✓"
}

# ── 启动交易引擎 ──────────────────────────────────────────────
start_engine() {
    local mode="${1:-}"
    local extra_args=""

    if [[ "$mode" == "--live" ]]; then
        extra_args="--live"
        log_info "启动交易引擎 (实盘模式)..."
    else
        log_info "启动交易引擎 (dry-run 模式)..."
    fi

    python3 main.py $extra_args \
        > "$LOG_DIR/engine.log" 2>&1 &
    local pid=$!
    echo "$pid" > "$PID_DIR/engine.pid"
    log_info "  交易引擎 PID=$pid"
    log_info "  日志: $LOG_DIR/engine.log"
}

# ── 启动看板 (Streamlit, 端口 8501) ──────────────────────────
start_dashboard() {
    log_info "启动交易看板 (端口 $DASHBOARD_PORT)..."

    python3 -m streamlit run dashboard/app.py \
        --server.port=$DASHBOARD_PORT \
        --server.address=0.0.0.0 \
        --server.headless=true \
        > "$LOG_DIR/dashboard.log" 2>&1 &
    local pid=$!
    echo "$pid" > "$PID_DIR/dashboard.pid"
    log_info "  看板 PID=$pid"
    log_info "  地址: http://localhost:$DASHBOARD_PORT"
}

# ── 启动排名看板 (端口 5183) ──────────────────────────────────
start_ranking() {
    log_info "启动排名看板 (端口 $RANKING_PORT)..."

    python3 -m streamlit run dashboard/ranking.py \
        --server.port=$RANKING_PORT \
        --server.address=0.0.0.0 \
        --server.headless=true \
        > "$LOG_DIR/ranking.log" 2>&1 &
    local pid=$!
    echo "$pid" > "$PID_DIR/ranking.pid"
    log_info "  排名看板 PID=$pid"
    log_info "  地址: http://localhost:$RANKING_PORT"
}

# ── 停止所有进程 ──────────────────────────────────────────────
stop_all() {
    log_info "停止所有进程..."

    for name in engine dashboard ranking; do
        local pidfile="$PID_DIR/${name}.pid"
        if [[ -f "$pidfile" ]]; then
            local pid=$(cat "$pidfile")
            if kill -0 "$pid" 2>/dev/null; then
                kill "$pid" 2>/dev/null || true
                log_info "  已停止 $name (PID=$pid)"
            else
                log_warn "  $name (PID=$pid) 已不存在"
            fi
            rm -f "$pidfile"
        fi
    done

    # 清理可能残留的 streamlit 进程
    pkill -f "streamlit run dashboard/" 2>/dev/null || true
    log_info "所有进程已停止"
}

# ── 健康检查 ──────────────────────────────────────────────────
health_check() {
    echo ""
    echo -e "${BLUE}╔══════════════════════════════════════════════════╗${NC}"
    echo -e "${BLUE}║       6celue 12币种交易系统 — 健康状态          ║${NC}"
    echo -e "${BLUE}╚══════════════════════════════════════════════════╝${NC}"
    echo ""

    # 检查各进程
    for name in engine dashboard ranking; do
        local pidfile="$PID_DIR/${name}.pid"
        local display_name=""
        case $name in
            engine)    display_name="交易引擎" ;;
            dashboard) display_name="交易看板 (:$DASHBOARD_PORT)" ;;
            ranking)   display_name="排名看板 (:$RANKING_PORT)" ;;
        esac

        if [[ -f "$pidfile" ]]; then
            local pid=$(cat "$pidfile")
            if kill -0 "$pid" 2>/dev/null; then
                local mem=$(ps -p "$pid" -o rss= 2>/dev/null | awk '{printf "%.0f", $1/1024}')
                local cpu=$(ps -p "$pid" -o %cpu= 2>/dev/null | tr -d ' ')
                echo -e "  ${GREEN}●${NC} $display_name  PID=$pid  内存=${mem}MB  CPU=${cpu}%"
            else
                echo -e "  ${RED}●${NC} $display_name  已崩溃 (PID=$pid 不存在)"
            fi
        else
            echo -e "  ${YELLOW}○${NC} $display_name  未启动"
        fi
    done

    echo ""

    # 检查端口
    echo "  端口状态:"
    for port in $DASHBOARD_PORT $RANKING_PORT; do
        if lsof -i :$port &>/dev/null; then
            echo -e "    ${GREEN}●${NC} :$port 在监听"
        else
            echo -e "    ${RED}●${NC} :$port 未监听"
        fi
    done

    echo ""

    # 检查状态文件
    local state_file="data/dashboard_state/state.json"
    if [[ -f "$state_file" ]]; then
        local age=$(( $(date +%s) - $(stat -c %Y "$state_file") ))
        if (( age < 60 )); then
            echo -e "  ${GREEN}●${NC} 状态文件: 最后更新 ${age}秒前"
        elif (( age < 300 )); then
            echo -e "  ${YELLOW}●${NC} 状态文件: 最后更新 ${age}秒前 (可能延迟)"
        else
            echo -e "  ${RED}●${NC} 状态文件: 最后更新 ${age}秒前 (可能已断线)"
        fi
    else
        echo -e "  ${YELLOW}○${NC} 状态文件: 不存在 (引擎尚未写入)"
    fi

    echo ""

    # 检查 .env 配置
    echo "  配置状态:"
    if [[ -f "$ENV_FILE" ]]; then
        source "$ENV_FILE" 2>/dev/null || true
        if [[ -n "${BINANCE_API_KEY:-}" ]] && [[ "$BINANCE_API_KEY" != "your_api_key_here" ]]; then
            echo -e "    ${GREEN}●${NC} API Key: 已配置"
        else
            echo -e "    ${YELLOW}○${NC} API Key: 未配置"
        fi
        echo -e "    ${GREEN}●${NC} Risk/笔: ${RISK_PCT:-1.5}%"
        echo -e "    ${GREEN}●${NC} 杠杆: ${LEVERAGE:-30}x"
        echo -e "    ${GREEN}●${NC} 币种数: ${#SYMBOLS[@]}"
    else
        echo -e "    ${RED}●${NC} .env 文件不存在"
    fi

    echo ""

    # 最近错误
    if [[ -f "$LOG_DIR/engine.log" ]]; then
        local errors=$(grep -c "ERROR" "$LOG_DIR/engine.log" 2>/dev/null || echo 0)
        local warns=$(grep -c "WARNING" "$LOG_DIR/engine.log" 2>/dev/null || echo 0)
        if (( errors > 0 )); then
            echo -e "  ${RED}●${NC} 引擎日志: $errors 个错误, $warns 个警告"
            echo "    最近错误:"
            grep "ERROR" "$LOG_DIR/engine.log" 2>/dev/null | tail -3 | sed 's/^/      /'
        else
            echo -e "  ${GREEN}●${NC} 引擎日志: 无错误, $warns 个警告"
        fi
    fi

    echo ""
}

# ── 主入口 ────────────────────────────────────────────────────
case "${1:-}" in
    --stop)
        stop_all
        ;;
    --status)
        health_check
        ;;
    --restart)
        stop_all
        sleep 2
        preflight_check "${2:-}"
        start_engine "${2:-}"
        start_dashboard
        start_ranking
        sleep 3
        health_check
        ;;
    *)
        preflight_check "${1:-}"

        # 停止旧进程
        stop_all 2>/dev/null || true
        sleep 1

        echo ""
        echo -e "${BLUE}════════════════════════════════════════════════════${NC}"
        echo -e "${BLUE}  6celue 12币种交易系统 — 正在启动                 ${NC}"
        echo -e "${BLUE}════════════════════════════════════════════════════${NC}"
        echo ""

        start_engine "${1:-}"
        start_dashboard
        start_ranking

        # 等待进程启动
        sleep 3
        health_check

        echo -e "${GREEN}系统启动完成！${NC}"
        echo ""
        echo "  交易看板: http://localhost:$DASHBOARD_PORT"
        echo "  排名看板: http://localhost:$RANKING_PORT"
        echo ""
        echo "  查看状态: ./start_all.sh --status"
        echo "  停止系统: ./start_all.sh --stop"
        echo "  查看日志: tail -f logs/engine.log"
        echo ""
        ;;
esac
