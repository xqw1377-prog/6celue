# 6celue 交易系统部署指南

## 项目概述

6celue 是一个基于 Binance 期货的交易系统，包含 6 个独立的交易策略：

1. BTC01 Filter — UTC 小时排除 + 非对称 Omega 阈值
2. Year1 Optimization Filter — 小时 + 星期几 + Omega 过滤器
3. Interceptor — 三重门防火墙（压力/一致性/流动性）
4. Omega Weights — 多因素信心评分
5. Evolution Engine — 自我修复漂移检测
6. PnL Manager — 仓位大小 + 分层获利了结

## 部署步骤

### 1. 克隆仓库并切换到正确分支

```bash
# 克隆仓库
git clone https://github.com/xqw1377-prog/6celue.git

# 进入目录
cd 6celue

# 切换到交易系统分支
git checkout devin/1775521308-trading-system-continue
```

### 2. 安装依赖

```bash
# 安装 Python 依赖
pip install -r requirements.txt
```

### 3. 配置环境变量

复制环境变量示例文件并填写你的 Binance API 密钥：

```bash
# 复制环境变量文件
cp .env.example .env

# 编辑 .env 文件，填入你的 Binance API 密钥
# 注意：需要开启「合约交易」权限，建议开启 IP 白名单
```

### 4. 运行交易系统

#### 干运行模式（默认，无实际订单）

```bash
python main.py
```

#### 实盘交易模式

```bash
python main.py --live
```

#### 使用测试网

```bash
python main.py --testnet
```

#### 自定义交易对

```bash
python main.py --symbols BTCUSDT ETHUSDT SOLUSDT
```

#### 调整杠杆

```bash
python main.py --leverage 10
```

### 5. 运行仪表板

```bash
# 启动 Streamlit 仪表板
streamlit run dashboard/app.py
```

## 项目结构

```
6celue/
├── agent/              # 交易代理
│   ├── __init__.py
│   └── trading_agent.py
├── config/             # 配置文件
│   └── settings.yaml
├── core/               # 核心功能
│   ├── __init__.py
│   ├── logic_alignment.py
│   ├── physics_engine.py
│   └── truth.py
├── dashboard/          # 仪表板
│   ├── __init__.py
│   ├── app.py
│   ├── state.py
│   └── theme.py
├── exchange/           # 交易所客户端
│   ├── __init__.py
│   ├── binance_client.py
│   └── binance_ws.py
├── risk/               # 风险管理
│   ├── __init__.py
│   ├── fund_allocator.py
│   ├── position_sizer.py
│   └── streak_cooldown.py
├── strategies/         # 交易策略
│   ├── __init__.py
│   ├── base.py
│   ├── btc01_filter.py
│   ├── daily_review.py
│   ├── evolution_engine.py
│   ├── interceptor.py
│   ├── omega_weights.py
│   ├── pnl_manager.py
│   └── year1_opt_filter.py
├── utils/              # 工具函数
│   ├── __init__.py
│   └── logger.py
├── .env.example        # 环境变量示例
├── .gitignore
├── README.md
├── main.py             # 主入口
└── requirements.txt    # 依赖项
```

## 注意事项

1. **API 密钥安全**：请妥善保管你的 Binance API 密钥，不要将其提交到版本控制系统。
2. **测试网测试**：在实盘交易前，建议先在测试网上进行充分测试。
3. **风险管理**：系统包含基本的风险管理功能，但请根据自己的风险承受能力调整参数。
4. **监控**：建议在运行系统时进行适当的监控，以便及时发现和解决问题。
5. **法律合规**：确保你的交易行为符合当地法律法规。

## 技术支持

如果遇到问题，请检查日志输出以获取详细信息。如需进一步帮助，请联系项目维护者。