# 6celue — 6策略币安交易系统

基于奇点验证器（Singularity Validator）的6策略自动交易系统，针对6个币种运行独立Agent，通过币安USDM永续合约执行交易。

## 系统架构

```
                    ┌─────────────────────────┐
                    │   Binance WebSocket      │
                    │   (3m K线实时流)          │
                    └────────┬────────────────┘
                             │
              ┌──────────────┼──────────────┐
              ▼              ▼              ▼
        ┌──────────┐  ┌──────────┐  ┌──────────┐
        │ Agent    │  │ Agent    │  │ Agent    │  ... (6个独立Agent)
        │ BTCUSDT  │  │ ETHUSDT  │  │ SOLUSDT  │
        └────┬─────┘  └────┬─────┘  └────┬─────┘
             │              │              │
             ▼              ▼              ▼
        ┌─────────────────────────────────────┐
        │         Physics Engine              │
        │   κ / Ω / entity / 4H空间锚点       │
        └────────────────┬────────────────────┘
                         │
        ┌────────────────▼────────────────────┐
        │       Signal Generation              │
        │  真空奇点 / 绞肉机 / EVENT_MODE      │
        └────────────────┬────────────────────┘
                         │
        ┌────────────────▼────────────────────┐
        │       6 Strategy Pipeline            │
        │  ① BTC01过滤  ② Year1优化过滤        │
        │  ③ 拦截器三闸  ④ Omega因子权重        │
        │  ⑤ 进化引擎    ⑥ PnL双轴管理         │
        └────────────────┬────────────────────┘
                         │
        ┌────────────────▼────────────────────┐
        │    Risk Management & Execution       │
        │  口径B冷静期 / ATR止损 / 仓位计算     │
        └────────────────┬────────────────────┘
                         │
                         ▼
                 Binance REST API
                 (下单 / 止损 / 止盈)
```

## 6个策略

| # | 策略 | 说明 |
|---|------|------|
| 1 | **BTC01 入场过滤** | 剔除弱势UTC小时 + 多空不对称Omega下界 |
| 2 | **Year1 优化过滤** | 在策略1基础上增加星期过滤维度 |
| 3 | **冷核开火拦截器** | 三道实时防火墙：压强阶跃/历史一致性/流动性深度 |
| 4 | **Omega 因子权重** | Spearman相关性加权多因子评分，调节仓位大小 |
| 5 | **进化引擎** | 监控胜率漂移，自动降权失效因子，逻辑版本自进化 |
| 6 | **PnL 双轴管理** | 压强驱动仓位 + 分段止盈（保本带/终局带）+ Omega溃散动态止损 |

## 6个交易币种

默认配置交易以下6个USDT永续合约：

- **BTCUSDT** — 比特币
- **ETHUSDT** — 以太坊
- **SOLUSDT** — Solana
- **BNBUSDT** — BNB
- **XRPUSDT** — XRP
- **DOGEUSDT** — 狗狗币

可通过命令行 `--symbols` 参数自定义。

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置 API 密钥

```bash
cp .env.example .env
# 编辑 .env 填入你的 Binance API Key 和 Secret
```

### 3. 模拟运行（Dry Run）

```bash
python main.py
```

### 4. 实盘交易

```bash
# 使用环境变量
export BINANCE_API_KEY=your_key
export BINANCE_API_SECRET=your_secret
python main.py --live

# 或直接传参
python main.py --live --api-key YOUR_KEY --api-secret YOUR_SECRET
```

### 5. 测试网

```bash
python main.py --testnet
```

## 命令行参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--symbols` | BTC ETH SOL BNB XRP DOGE | 交易币种列表 |
| `--live` | false | 启用实盘交易 |
| `--testnet` | false | 使用币安测试网 |
| `--leverage` | 30 | 杠杆倍数 |
| `--log-level` | INFO | 日志级别 |
| `--api-key` | env | API密钥 |
| `--api-secret` | env | API密钥 |

## 项目结构

```
6celue/
├── main.py                    # 主入口/编排器
├── config/
│   └── settings.yaml          # 全局配置
├── core/
│   ├── truth.py               # 全局常数（唯一标尺）
│   ├── physics_engine.py      # 物理引擎（κ/Ω/entity）
│   └── logic_alignment.py     # 统一逻辑层（信号生成）
├── strategies/
│   ├── base.py                # 策略基类
│   ├── btc01_filter.py        # 策略1：BTC01入场过滤
│   ├── year1_opt_filter.py    # 策略2：Year1优化过滤
│   ├── interceptor.py         # 策略3：冷核开火拦截器
│   ├── omega_weights.py       # 策略4：Omega因子权重
│   ├── evolution_engine.py    # 策略5：进化引擎
│   └── pnl_manager.py         # 策略6：PnL双轴管理
├── exchange/
│   ├── binance_client.py      # 币安REST API客户端
│   └── binance_ws.py          # 币安WebSocket实时流
├── agent/
│   └── trading_agent.py       # 独立交易Agent
├── risk/
│   ├── streak_cooldown.py     # 口径B连亏冷静期
│   └── position_sizer.py      # 仓位计算
└── utils/
    └── logger.py              # 日志工具
```

## 风险管理

- **口径B冷静期**：BTC连续4次止损后暂停12小时；其他币种连续3次止损后暂停10小时
- **ATR止损**：基于14周期ATR的动态止损
- **仓位控制**：固定比例风险模型（默认每笔风险1.5%账户余额）
- **Omega溃散检测**：Omega从高压快速回落时紧急平仓
- **分段止盈**：到达50%预期收益时减仓30%并保本止损，到达100%时全部平仓

## 核心物理量

| 物理量 | 公式 | 含义 |
|--------|------|------|
| entity | \|close - open\| | K线实体大小 |
| κ (kappa) | Σentity(480) / Σvolume(480) | 24H能量转化系数 |
| d_theory | volume × κ | 理论位移 |
| Ω (Omega) | entity / d_theory | 无量纲压强比 |

- **真空奇点**: Ω > 2.8 且缩量 → 阻力消失，反转信号
- **绞肉机**: 贴边 + 低Ω → 巨量承接
- **EVENT_MODE**: entity > 3×均值 → 湍流环境，禁止交易
