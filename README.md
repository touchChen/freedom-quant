# FreedomQuant

**A-share investment research toolkit focused on financial fundamentals, valuation and systematic strategy research.**

FreedomQuant（财务自由量化研究）是一个面向中国 A 股市场的 Python 研究项目，逐步整合行情数据、财务指标、估值分析、股票筛选和策略回测。

> 免责声明：本项目仅用于学习与投资研究，不构成投资建议。历史表现不代表未来收益。数据可能存在延迟、缺失、复权口径差异或供应商错误，投资决策前请独立核验。

## 当前版本

MVP(Minimum Viable Product) 起步版本包含：
- AkShare 行情数据适配器（按需安装）
- 日线历史行情获取
- 常用财务指标计算（ROE、净利率、资产负债率）
- 基于 CSV 的基础财务指标计算
- 简单均线策略回测示例
- CLI 命令入口与单元测试

## 环境要求

- Python 3.11+
- 推荐使用虚拟环境
- 行情接口需要联网；第三方数据接口可能调整或限流

## 安装

```bash
git clone https://github.com/touchChen/freedom-quant.git
cd freedom-quant
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev,data]"
```

## 快速开始

```bash
# 获取单只股票日线行情
freedomquant history 600519 --start 20240101 --end 20241231

# 保存行情 CSV
freedomquant history 600519 --start 20240101 --end 20241231 --output data/raw/600519.csv

# 计算基础财务指标
freedomquant fundamentals data/sample_financials.csv

# 财务阈值筛选(小数口径,0.15 即 15%)
freedomquant screen data/sample_financials.csv --min-roe 0.10 --max-debt-to-assets 0.6

# 运行均线策略示例
freedomquant backtest data/sample_prices.csv --fast 2 --slow 4
```

> 数据源说明:行情与财务数据默认走东方财富,被限流时自动回退腾讯/新浪
> (日线:东财 → 腾讯 → 新浪;报表:东财 → 新浪),列名与单位已统一归一化。

## 项目结构

```text
freedom-quant/
├── .github/workflows/       # CI
├── configs/                 # 项目配置（预留）
├── data/                    # 示例数据；真实数据默认不提交
├── docs/                    # 设计文档
├── notebooks/               # 研究笔记（预留）
├── src/freedomquant/
│   ├── analysis/            # 财务指标、估值与筛选
│   ├── backtest/            # 策略回测
│   ├── data/                # 数据源适配器
│   └── cli.py               # 命令行入口
└── tests/                   # 自动化测试
```

## 研究原则

1. 原始数据与加工数据分离，保留数据来源、抓取时间和口径说明。
2. 财务数据按报告期管理，区分报告期、公告日和交易日。
3. 回测必须逐步纳入交易费用、停牌、涨跌停、退市与幸存者偏差；当前示例尚未覆盖这些约束。
4. 不把单一指标（例如低 PE 或高 ROE）直接等同于投资价值。
5. 不在仓库中提交 API 密钥、个人持仓或未经授权的数据。

## 开发

```bash
pip install -e ".[dev,data]"
ruff check .
pytest
```

## Roadmap

- [x] 项目骨架、CLI、行情数据适配器
- [x] 基础财务指标与示例回测
- [ ] A 股全市场股票列表与定期更新
- [ ] 财报数据标准化、TTM 与同比/环比分析
- [ ] PE/PB/股息率历史分位估值
- [ ] 多因子选股与行业中性化
- [ ] 交易成本、停复牌、涨跌停约束回测
- [ ] 投资组合跟踪与风险归因
- [ ] Web 可视化研究工作台
- [ ] AI 财报阅读与研究报告生成

## License

MIT
