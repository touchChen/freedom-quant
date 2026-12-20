"""FreedomQuant 命令行入口(quant 命令的实现).

本文件基于 Typer 框架构建二十个子命令:

- ``quant history``      从 AkShare 拉取 A 股日线行情
- ``quant financials``   从 AkShare 拉取财务报表,生成 fundamentals 所需的 CSV
- ``quant fundamentals`` 计算财务比率:读 CSV,或用 --symbol 在线取数(免中间文件)
- ``quant screen``       按财务阈值筛选:ROE / 资产负债率 / 营收增速
- ``quant growth``       单季拆分、TTM 与同比/环比增速
- ``quant valuation``    PE/PB/股息率历史分位估值(股息率由分红明细+不复权价推导)
- ``quant rank``         多因子打分与行业中性化排名
- ``quant backtest``     双均线回测(支持成本、停牌、涨跌停约束)
- ``quant scan``         短线突破候选榜单:快照粗筛 + 日线精筛(两段漏斗)
- ``quant replay``       突破策略历史回放(与 scan 同一套规则,含 T+1/成本/涨跌停)
- ``quant track``        信号日志的滚动跟踪:月度胜率/单笔净收益体检(paper tracking)
- ``quant stocks``       全市场股票列表(缓存新鲜度支持定期更新)
- ``quant portfolio``    组合持仓快照、风险指标与收益归因
- ``quant account``      实盘台账:开户 / 查看持仓 / 录入成交 / 成交流水
- ``quant plan``         每日决策计划:结合台账给出买卖建议(T+1/整手/费用)
- ``quant cross-section`` 全市场横截面:按报告期的财务快照,或当日行情快照
- ``quant ingest``       数据入库:股票 / 财务 / 日线 / 快照 / 交易日历 / catchup 补漏
- ``quant db``           数据库管理:覆盖状态 / 完整性校验 / 质量问题 / 台账镜像 / 备份
- ``quant collect``      后台采集器:多线程日线增量 / 数据源轮询 / 全局限速 / 常驻轮询
- ``quant serve``        启动 FastAPI 接口服务(React 工作台后端)

调用示例::

    # 行情:拉取日线并预览 / 存盘
    quant history 600031 --start 20260101 --end 20261231
    quant history 600031 --start 20260101 --end 20261231 --output prices_600031.csv

    # 财务报表:生成 fundamentals 所需的 CSV(默认最近8期,可 --yearly 只要年报)
    quant financials 600031
    quant financials 600031 --yearly --limit 5 --output data/fin_600031.csv

    # 财务比率:离线读 CSV,或 --symbol 在线取数一步到位
    quant fundamentals financials_600031.csv
    quant fundamentals --symbol 600031 --yearly

    # 财务筛选:阈值用小数(0.15 即 15%),至少给一个过滤条件
    quant screen financials_600031.csv --min-roe 0.1 --max-debt-to-assets 0.7
    quant screen --symbol 600031 --yearly --min-revenue-growth 0.1

    # TTM 与增速:累计报表拆单季,算 TTM / 同比 / 环比(默认最近12期)
    quant growth financials_600031.csv
    quant growth --symbol 600031

    # 估值分位:当前 PE/PB(及 CSV 自带的 dv_ttm 股息率)在历史中的位置(可 --years 5 只看近5年)
    quant valuation --symbol 600031 --years 5

    # 多因子排名:横截面 CSV(每行一只股票),负权重表示越小越好
    quant rank data/sample_factors.csv --weight roe=0.6 --weight pe_ttm=-0.4 --top 10

    # 双均线回测:默认含佣金/印花税/滑点与涨跌停约束,可归零回到无摩擦模型
    quant backtest prices_600031.csv
    quant backtest --symbol 600031 --start 20260101 --end 20261231 --fast 20 --slow 60

    # 短线突破扫描:当日快照粗筛 -> 候选逐只日线精筛,出买入候选榜单
    # --record 同时把榜单追加进信号日志(同日重跑覆盖当日),供 quant track 体检
    quant scan --output signals_$(date +%Y%m%d).csv --record data/processed/signals_log.csv
    quant scan --refresh --max-candidates 40 --min-mv 80

    # 信号跟踪:读取日志,按同款退出规则统计已实现信号的月度胜率与平均净收益
    quant track data/processed/signals_log.csv

    # 突破策略历史回放:验证 scan 同款规则在该标的历史上的胜率和收益
    quant replay 600031 --start 20250101 --end 20251231 --hold-days 5

    # 股票列表:--output 落盘,--max-age-days 内复用缓存(定期更新)
    quant stocks --output data/processed/stock_list.csv --max-age-days 7

    # 组合跟踪:价格 CSV 带 date 列时额外输出风险指标与收益归因
    quant portfolio holdings.csv prices.csv

    # 实盘台账:开户 → 录入实际成交 → 查看持仓与流水
    quant account init --cash 100000
    quant account fill buy 600031 1000 10.0
    quant account show

    # 每日计划:prices 需 symbol,close(带 date 列自动取每股最新)
    quant plan prices.csv --candidates cross_section.csv --weight roe=0.6 --weight pe_ttm=-0.4

    # 数据入库:先股票列表与日历,再财务/日线/快照(cron 每交易日收盘后)
    # (任何 ingest 命令都会自动建库建表,也可先显式 quant db init)
    quant ingest stocks --archive
    quant ingest calendar
    quant ingest earnings --period 20250930
    quant ingest earnings --backfill 2018-2025
    quant ingest daily -s 600031 --start 20180101
    quant ingest daily --all
    quant ingest daily --retry-failed
    quant ingest snapshot

    # 数据库管理:建库建表 / 覆盖状态 / 异常清单 / 台账镜像 / 备份 / 数据版本
    quant db init
    quant db status
    quant db issues --status unresolved
    quant db sync-ledger
    quant db backup
    quant db manifest --snapshot

    # 后台采集:常驻循环(股票/日历每日一次 + 并行日线增量 + 收盘快照)
    quant collect run --once            # 前台跑一轮,验证配置
    quant collect start                 # 脱离终端后台常驻(日志 logs/collect.log)
    quant collect status                # 进程 / 最近日志 / 最新日线任务
    quant collect stop                  # SIGTERM 干净退出,进度保留续传

    # 任意子命令的完整参数说明
    quant <子命令> --help

原理速览:Typer 通过读取函数签名的"类型注解 + 默认值"自动生成
命令行参数解析。函数参数默认值里的 ``typer.Argument(...)`` /
``typer.Option(...)`` 并不是真正的缺省值,而是参数元数据
(帮助文本、校验规则等),运行时会被用户传入的命令行参数替换。

pyproject.toml 中的入口点: ``quant = "freedomquant.cli:app"``
表示执行 ``quant`` 命令时实际调用本模块的 ``app`` 对象。
"""

import os
import time
from contextlib import nullcontext
from pathlib import Path  # 跨平台文件路径对象,自带 parent/mkdir 等便捷方法

import pandas as pd  # 表格数据处理,所有子命令的返回值都是 DataFrame
import typer  # 命令行框架:函数 -> 子命令,参数注解 -> 命令行选项
from rich.console import Console  # 终端彩色输出
from rich.table import Table  # 终端表格渲染

# 项目内部功能模块:CLI 只做"参数解析 + 结果展示",业务逻辑都在这些模块里
from freedomquant.analysis.factors import composite_score
from freedomquant.analysis.fundamentals import add_revenue_growth, calculate_ratios
from freedomquant.analysis.screening import screen_stocks
from freedomquant.analysis.ttm import add_ttm, add_yoy_qoq, single_quarter
from freedomquant.analysis.valuation import valuation_percentiles
from freedomquant.backtest.engine import extract_trades, simulate
from freedomquant.backtest.moving_average import run_moving_average_backtest
from freedomquant.backtest.portfolio import replay as portfolio_replay
from freedomquant.data import collect_service, repository
from freedomquant.data import collector as collect_ops
from freedomquant.data import ingest as ingest_ops
from freedomquant.data import verify as verify_ops
from freedomquant.data.akshare_provider import AkShareProvider
from freedomquant.data.store import Store
from freedomquant.portfolio.ledger import Ledger
from freedomquant.portfolio.planner import generate_plan
from freedomquant.portfolio.tracker import portfolio_snapshot, risk_report
from freedomquant.strategy.base import get_strategy, list_strategies
from freedomquant.strategy.breakout import (
    generate_signals,
    price_limit_pct,
    scan_candidates,
)
from freedomquant.strategy.picks import strategy_picks
from freedomquant.strategy.signals import append_signals, evaluate_signals, summarize

# akshare 内部用 tqdm 刷进度条,写进日志是 █ 方块 + 回车,纯文本展示即乱码。
# 须在 tqdm 首次导入前设好(envwrap 在导入时缓存);CLI 与后台子进程都经此入口。
os.environ.setdefault("TQDM_DISABLE", "1")

# Typer 应用对象:所有子命令通过 @app.command() 装饰器注册到它上面
app = typer.Typer(help="FreedomQuant — A-share investment research toolkit")

# 全局共享一个 Console 实例(创建成本高,且统一输出样式)
console = Console()

# 台账默认位置:data/processed 已被 gitignore,个人持仓不入库
_DEFAULT_STATE = Path("data/processed/ledger.json")


# 本地数据库默认位置(设计见 docs/DATABASE_VALIDATION.md);
# FREEDOMQUANT_DB 环境变量可整体重定向,选项默认 None 在运行时解析
def _resolve_db(db: Path | None) -> Path:
    return db if db is not None else repository.default_db_path()


# ingest/db/collect 命令组的选项默认值(导入时解析一次;读路径命令在运行时解析)
_DEFAULT_DB = repository.default_db_path()


def _print_table(frame: pd.DataFrame, title: str) -> None:
    """把 DataFrame 渲染成 rich 表格打印(fundamentals / screen 共用)。"""
    table = Table(title=title)
    # 列头取 DataFrame 的列名(逐列添加,保持原顺序)
    for column in frame.columns:
        table.add_column(str(column))
    # astype(object):允许同一列混排数字和字符串;
    # where(notna, "-"):把所有 NaN 替换成占位符 "-",避免显示 "nan"
    rows = frame.astype(object).where(pd.notna(frame), "-")
    # itertuples 逐行迭代(index=False 不含行号,name=None 输出普通 tuple);
    # add_row(*...) 把整行解包为位置参数,每个值转成字符串
    for row in rows.itertuples(index=False, name=None):
        table.add_row(*(str(value) for value in row))
    console.print(table)


def _load_financials(
    csv_file: Path | None,
    symbol: str | None,
    *,
    yearly: bool,
    limit: int,
    db: Path | None = None,
    refresh: bool = False,
) -> pd.DataFrame:
    """fundamentals / screen / growth 共用:CSV 或 --symbol(DB 优先,miss 才抓取落库)。"""
    # 数据源校验写成显式三分支(而非一行异或表达式),
    # 让 Pylance 能在 elif 分支把 csv_file 收窄为 Path
    if symbol is not None:
        if csv_file is not None:
            raise typer.BadParameter("CSV path and --symbol are mutually exclusive")
        try:
            with _open_store(_resolve_db(db)) as store:
                frame = repository.financials(
                    store, symbol, yearly=yearly, limit=limit, refresh=refresh
                )
        except (ImportError, RuntimeError, ValueError) as exc:
            console.print(f"[red]数据获取失败：{exc}[/red]")
            raise typer.Exit(code=1) from exc
        if frame.empty:
            console.print(f"[yellow]{symbol} 没有获取到财务数据,请检查代码是否正确[/yellow]")
            raise typer.Exit(code=1)
    elif csv_file is not None:
        frame = pd.read_csv(csv_file)
    else:
        raise typer.BadParameter("provide either a CSV path or --symbol")
    return frame


def _parse_weights(weight: list[str]) -> dict[str, float]:
    """把可重复的 --weight name=value 解析成字典(rank / plan 共用)。"""
    weights: dict[str, float] = {}
    for item in weight:
        name, separator, value = item.partition("=")
        if not separator:
            raise typer.BadParameter(f"weight must look like name=value, got '{item}'")
        try:
            weights[name.strip()] = float(value)
        except ValueError as exc:
            raise typer.BadParameter(f"invalid weight value in '{item}'") from exc
    return weights


def _parse_params(param: list[str]) -> dict:
    """把可重复的 --param k=v 解析成策略参数字典(自动推断 int/float/bool)。"""
    params: dict = {}
    for item in param:
        name, separator, value = item.partition("=")
        if not separator:
            raise typer.BadParameter(f"param must look like k=v, got '{item}'")
        value = value.strip()
        if value.lower() in ("true", "false"):
            params[name.strip()] = value.lower() == "true"
            continue
        for cast in (int, float):
            try:
                params[name.strip()] = cast(value)
                break
            except ValueError:
                continue
        else:
            params[name.strip()] = value
    return params


def _load_ledger(state: Path) -> Ledger:
    """读取台账,不存在时给出开户指引并退出(account / plan 共用)。"""
    try:
        return Ledger.load(state)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------- 行情获取 --
@app.command()
def history(
    # ... 表示必填参数;help 会出现在 `quant history --help` 中
    symbol: str = typer.Argument(..., help="A-share symbol, e.g. 600031"),
    start: str = typer.Option(..., help="Start date: YYYYMMDD"),
    end: str = typer.Option(..., help="End date: YYYYMMDD"),
    # Path | None 类型 + 默认 None:不传 --output 时值为 None
    output: Path | None = typer.Option(None, help="Optional CSV output path"),
    adjust: str = typer.Option("hfq", help="hfq (adjusted, default) / raw (real trade prices)"),
    refresh: bool = typer.Option(False, help="Force refetch from the provider and store"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Daily prices: read local DB first; fetch and store only on miss or --refresh."""
    try:
        with _open_store(_resolve_db(db)) as store:
            frame = repository.daily_history(
                store, symbol, start, end, adjust=adjust, refresh=refresh
            )
    except (ImportError, RuntimeError, ValueError) as exc:
        # 只捕获预期异常,打印友好中文提示;
        # raise ... from exc 保留原始异常链,便于调试
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc  # 以退出码 1 结束,shell 可感知失败
    if frame.empty:
        console.print(f"[yellow]{symbol} 区间内没有行情数据[/yellow]")
        raise typer.Exit(code=1)
    if output:
        # 用户指定了 --output:落盘为 CSV
        # parents=True 自动创建所有缺失的上级目录;exist_ok=True 目录已存在不报错
        output.parent.mkdir(parents=True, exist_ok=True)
        # utf-8-sig 带 BOM,Excel 打开中文列名不乱码;index=False 不写行索引
        frame.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存：{output}[/green]")
    else:
        # 未指定输出:终端预览最近 10 行
        console.print(frame.tail(10).to_string(index=False))


# ---------------------------------------------------------------- 财务数据获取 --
@app.command()
def financials(
    symbol: str = typer.Argument(..., help="A-share symbol, e.g. 600031"),
    # 不给 --output 时默认写到 financials_<symbol>.csv,方便直接喂给 fundamentals
    output: Path = typer.Option(None, help="CSV output path (default: financials_<symbol>.csv)"),
    limit: int = typer.Option(8, min=1, help="Number of recent reporting periods to keep"),
    yearly: bool = typer.Option(False, help="Keep annual reports only"),
    refresh: bool = typer.Option(False, help="Force refetch from the provider and store"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Financial statements (DB first) saved as the CSV for `quant fundamentals`."""
    try:
        with _open_store(_resolve_db(db)) as store:
            frame = repository.financials(
                store, symbol, yearly=yearly, limit=limit, refresh=refresh
            )
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if frame.empty:
        console.print(f"[yellow]{symbol} 没有获取到财务数据,请检查代码是否正确[/yellow]")
        raise typer.Exit(code=1)
    target = output or Path(f"financials_{symbol}.csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    # 与 history 相同:不写行索引,utf-8-sig 便于 Excel 打开
    frame.to_csv(target, index=False, encoding="utf-8-sig")
    console.print(f"[green]已保存 {len(frame)} 期财务数据：{target}[/green]")
    console.print(f"[dim]下一步：quant fundamentals {target}[/dim]")


# ---------------------------------------------------------------- 财务分析 --
@app.command()
def fundamentals(
    # 位置参数默认 None 即变可选;exists/readable 只在真正传入时才校验。
    # CSV 与 --symbol 二选一:前者离线,后者直接调用 financials 的 provider 方法
    csv_file: Path | None = typer.Argument(None, exists=True, readable=True),
    # 与 quant financials 对齐的参数(仅 --symbol 模式生效)
    symbol: str | None = typer.Option(
        None, "--symbol", "-s", help="Fetch from AkShare instead of a CSV"
    ),
    limit: int = typer.Option(8, min=1, help="Reporting periods to keep (symbol mode)"),
    yearly: bool = typer.Option(False, help="Annual reports only (symbol mode)"),
    refresh: bool = typer.Option(False, help="Force refetch from the provider (symbol mode)"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Calculate basic financial ratios from a CSV or live AkShare data (--symbol)."""
    frame = _load_financials(csv_file, symbol, yearly=yearly, limit=limit, db=db, refresh=refresh)
    # 交给分析模块计算比率,返回结果 DataFrame
    result = calculate_ratios(frame)
    _print_table(result, "基础财务指标")


# ---------------------------------------------------------------- 财务筛选 --
@app.command()
def screen(
    # 与 fundamentals 完全相同的双数据源约定
    csv_file: Path | None = typer.Argument(None, exists=True, readable=True),
    symbol: str | None = typer.Option(
        None, "--symbol", "-s", help="Fetch from AkShare instead of a CSV"
    ),
    limit: int = typer.Option(8, min=1, help="Reporting periods to keep (symbol mode)"),
    yearly: bool = typer.Option(False, help="Annual reports only (symbol mode)"),
    # 阈值一律用小数(0.15 = 15%),与分析模块的口径一致
    min_roe: float | None = typer.Option(None, help="Keep periods with roe_simple >= VALUE"),
    max_debt_to_assets: float | None = typer.Option(
        None, help="Keep periods with debt_to_assets <= VALUE"
    ),
    min_revenue_growth: float | None = typer.Option(
        None, help="Keep periods with revenue growth >= VALUE (needs >= 2 periods)"
    ),
    refresh: bool = typer.Option(False, help="Force refetch from the provider (symbol mode)"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Filter reporting periods by fundamental thresholds from a CSV or live AkShare data."""
    # 没有任何阈值时筛选无意义(等于全量输出),提前拒绝
    if min_roe is None and max_debt_to_assets is None and min_revenue_growth is None:
        raise typer.BadParameter(
            "provide at least one filter: --min-roe / --max-debt-to-assets / --min-revenue-growth"
        )
    frame = _load_financials(csv_file, symbol, yearly=yearly, limit=limit, db=db, refresh=refresh)
    # 先算比率(roe_simple / debt_to_assets 等),再补营收环比增速
    ratios = calculate_ratios(frame)
    enriched = add_revenue_growth(ratios)
    # 阈值过滤:NaN(首期无对比基数、缺数据)不会通过任何 min/max 条件
    result = screen_stocks(
        enriched,
        min_roe=min_roe,
        max_debt_to_assets=max_debt_to_assets,
        min_revenue_growth=min_revenue_growth,
    )
    if result.empty:
        console.print("[yellow]没有报告期通过筛选,可尝试放宽阈值[/yellow]")
        raise typer.Exit(code=1)
    console.print(f"[green]{len(result)}/{len(enriched)} 个报告期通过筛选[/green]")
    _print_table(result, "财务筛选结果")


# ---------------------------------------------------------------- 均线回测 --
@app.command()
def backtest(
    # 同 fundamentals:CSV 与 --symbol 二选一,--symbol 模式直接复用 history 的数据源
    csv_file: Path | None = typer.Argument(None, exists=True, readable=True),
    symbol: str | None = typer.Option(
        None, "--symbol", "-s", help="Fetch prices from AkShare instead of a CSV"
    ),
    # 在线取价必须给区间(与 quant history 的必填项对齐)
    start: str | None = typer.Option(None, help="Start date: YYYYMMDD (with --symbol)"),
    end: str | None = typer.Option(None, help="End date: YYYYMMDD (with --symbol)"),
    # min 参数:Typer 自动校验取值下限;20/60 为默认窗口(约1个月/3个月交易日)
    fast: int = typer.Option(20, min=1),
    slow: int = typer.Option(60, min=2),
    commission: float = typer.Option(0.00025, min=0, help="Commission rate per trade (万2.5)"),
    stamp_duty: float = typer.Option(0.0005, min=0, help="Stamp duty on sells (0.05%)"),
    slippage: float = typer.Option(0.001, min=0, help="Slippage rate per trade"),
    price_limit: float = typer.Option(
        10.0, min=0, help="Daily limit %: 10 main board / 20 STAR-ChiNext / 5 ST; 0 disables"
    ),
    refresh: bool = typer.Option(False, help="Force refetch prices (symbol mode)"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Run a moving-average backtest on a CSV or live AkShare prices (--symbol)."""
    # 业务约束:快线窗口必须小于慢线窗口,否则均线交叉无意义。
    # BadParameter 会让 Typer 打印错误并以非零码退出
    if fast >= slow:
        raise typer.BadParameter("fast must be smaller than slow")
    # 同 fundamentals:显式三分支,兼顾互斥校验与 Pylance 类型收窄
    if symbol is not None:
        if csv_file is not None:
            raise typer.BadParameter("CSV path and --symbol are mutually exclusive")
        if not (start and end):
            raise typer.BadParameter("--start and --end are required with --symbol")
        try:
            with _open_store(_resolve_db(db)) as store:
                prices = repository.daily_history(
                    store, symbol, start, end, adjust="hfq", refresh=refresh
                )
        except (ImportError, RuntimeError, ValueError) as exc:
            console.print(f"[red]数据获取失败：{exc}[/red]")
            raise typer.Exit(code=1) from exc
    elif csv_file is not None:
        prices = pd.read_csv(csv_file)
    else:
        raise typer.BadParameter("provide either a CSV path or --symbol")
    # 核心回测逻辑在 backtest 模块中,这里只传参数并展示结果
    result = run_moving_average_backtest(
        prices,
        fast_window=fast,
        slow_window=slow,
        commission_rate=commission,
        stamp_duty_rate=stamp_duty,
        slippage_rate=slippage,
        price_limit_pct=price_limit or None,
    )
    # 预览最近 10 行明细(含每日净值等列)
    console.print(result.tail(10).to_string(index=False))
    if not result.empty:
        # strategy_equity 是累计净值序列(初始为 1.0):
        # 末值 - 1 即策略累计收益率,:.2% 格式化为百分数
        frictions = commission or stamp_duty or slippage or price_limit
        label = "含成本与交易约束" if frictions else "无摩擦"
        console.print(f"策略累计收益（{label}）：{result['strategy_equity'].iloc[-1] - 1:.2%}")


# ---------------------------------------------------------------- 短线扫描 --
@app.command()
def scan(
    output: Path | None = typer.Option(None, help="CSV output path for the candidate list"),
    record: Path | None = typer.Option(
        None, help="Append today's list to this signal log CSV (for `quant track`)"
    ),
    cache_dir: Path = typer.Option(Path("data/raw"), help="Daily snapshot cache directory"),
    refresh: bool = typer.Option(False, help="Ignore today's cached snapshot and refetch"),
    max_candidates: int = typer.Option(
        30, min=1, help="Coarse-passed symbols entering the daily-history fine pass"
    ),
    top: int = typer.Option(20, min=1, help="Rows kept in the final table (sorted by vol_ratio)"),
    lookback_days: int = typer.Option(
        120, min=45, help="Calendar days of daily history fetched per candidate"
    ),
    pause: float = typer.Option(0.3, min=0, help="Sleep seconds between history requests"),
    # 粗筛阈值:change_pct / turnover 为百分数,市值以"亿"计更顺手
    min_change: float = typer.Option(2.0, help="Min today's change %% (momentum floor)"),
    max_change: float = typer.Option(7.0, help="Max today's change %% (avoid chasing limit-ups)"),
    min_turnover: float = typer.Option(3.0, help="Min turnover %% (activity floor)"),
    max_turnover: float = typer.Option(15.0, help="Max turnover %% (skip overheated names)"),
    min_mv: float = typer.Option(50.0, min=0, help="Min total market cap in 亿元"),
    # 精筛/退出参数(与 replay 保持同名同义)
    min_vol_ratio: float = typer.Option(2.0, min=0, help="Volume ratio vs 5-day average"),
    high_window: int = typer.Option(20, min=5, help="Breakout window (trading days)"),
    hold_days: int = typer.Option(5, min=1, help="Planned holding period for the exit rule"),
    atr_mult: float = typer.Option(2.0, min=0, help="ATR stop multiple; 0 disables the stop"),
    no_alignment: bool = typer.Option(
        False, "--no-alignment", help="Skip the MA5>MA10>MA{high_window} requirement"
    ),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Scan today's short-term breakout candidates (snapshot coarse + daily fine filter)."""
    today = pd.Timestamp.now()
    date_tag = today.strftime("%Y%m%d")
    cache = cache_dir / f"snapshot_{date_tag}.csv"
    snapshot: pd.DataFrame | None = None
    if cache.exists() and not refresh:
        try:
            snapshot = pd.read_csv(cache, dtype={"symbol": str})
            console.print(f"[green]复用当日快照缓存：{cache}（{len(snapshot)} 只）[/green]")
        except Exception:
            snapshot = None  # 缓存损坏 → 重新在线取数
    with _open_store(_resolve_db(db)) as store:
        if snapshot is None:
            try:
                snapshot = repository.market_snapshot(store, refresh=refresh)
            except (ImportError, RuntimeError, ValueError) as exc:
                console.print(f"[red]行情快照获取失败：{exc}[/red]")
                raise typer.Exit(code=1) from exc
            if snapshot.empty:
                console.print("[yellow]行情快照为空,请稍后重试[/yellow]")
                raise typer.Exit(code=1)
            cache.parent.mkdir(parents=True, exist_ok=True)
            snapshot.to_csv(cache, index=False, encoding="utf-8-sig")
        start = (today - pd.Timedelta(days=lookback_days)).strftime("%Y%m%d")

        def load_daily(symbol: str) -> pd.DataFrame:
            # DB 优先;miss 才抓取,pause 只作用于真正的网络请求
            return repository.daily_history(
                store, symbol, start, date_tag, pause=pause, refresh=refresh
            )

        report, skipped = scan_candidates(
            snapshot,
            load_daily,
            max_candidates=max_candidates,
            hold_days=hold_days,
            atr_mult=atr_mult,
            coarse={
                "min_change_pct": min_change,
                "max_change_pct": max_change,
                "min_turnover": min_turnover,
                "max_turnover": max_turnover,
                "min_total_mv": min_mv * 1e8,
            },
            entry={
                "high_window": high_window,
                "min_vol_ratio": min_vol_ratio,
                "require_alignment": not no_alignment,
                "max_change_pct": max_change,
            },
        )
    console.print(f"[cyan]精筛上限 {max_candidates} 只,其中取数失败/历史不足 {skipped} 只[/cyan]")
    if report.empty:
        console.print("[yellow]今日没有标的通过突破筛选,可放宽阈值或明日再扫[/yellow]")
        raise typer.Exit(code=0)
    shown = report.head(top)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        shown.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存 {len(shown)} 只候选：{output}[/green]")
    if record is not None:
        # 记录的是最终榜单(--top 截断后);同日重跑覆盖当日记录,不会重复计样本
        logged = append_signals(record, shown, pd.Timestamp.now().strftime("%Y-%m-%d"))
        console.print(f"[green]已写入信号日志（累计 {len(logged)} 行）：{record}[/green]")
    console.print(f"[green]{len(shown)} 只短线突破候选(按量比降序)[/green]")
    _print_table(shown, f"短线突破候选 {date_tag}")
    console.print("[dim]下一步：quant replay <代码> --start ... --end ... 验证规则历史表现[/dim]")


# ---------------------------------------------------------------- 信号跟踪 --
@app.command()
def track(
    log: Path = typer.Argument(
        ..., exists=True, readable=True, help="Signal log written by `quant scan --record`"
    ),
    hold_days: int = typer.Option(5, min=1, help="Exit rule: must match the scan parameters used"),
    atr_mult: float = typer.Option(2.0, min=0, help="ATR stop multiple; 0 = time-exit only"),
    commission: float = typer.Option(0.00025, min=0),
    stamp_duty: float = typer.Option(0.0005, min=0),
    slippage: float = typer.Option(0.001, min=0),
    max_symbols: int = typer.Option(0, min=0, help="Track at most N symbols (0 = all)"),
    pause: float = typer.Option(0.3, min=0, help="Sleep seconds between history requests"),
    output: Path | None = typer.Option(None, help="Optional CSV of per-signal outcomes"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Track realized outcomes of recorded breakout signals (paper stats)."""
    table = pd.read_csv(log, dtype={"symbol": str})
    if table.empty or "scan_date" not in table.columns:
        console.print(f"[red]信号日志为空或缺少 scan_date 列：{log}[/red]")
        raise typer.Exit(code=1)
    first_scan = pd.to_datetime(table["scan_date"], errors="coerce").min()
    if pd.isna(first_scan):
        console.print("[red]scan_date 列无法解析为日期[/red]")
        raise typer.Exit(code=1)
    # 起始日留 40 天缓冲:ATR14 等指标在信号日之前就需要预热样本
    start = (first_scan - pd.Timedelta(days=40)).strftime("%Y%m%d")
    end = pd.Timestamp.now().strftime("%Y%m%d")

    with _open_store(_resolve_db(db)) as store:

        def load_daily(symbol: str) -> pd.DataFrame:
            return repository.daily_history(store, symbol, start, end, pause=pause)

        results = evaluate_signals(
            table,
            load_daily,
            hold_days=hold_days,
            atr_mult=atr_mult,
            fee_load=2 * (commission + slippage) + stamp_duty,
            max_symbols=max_symbols,
        )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        results.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存逐信号明细：{output}[/green]")
    monthly, overall = summarize(results)
    console.print(
        f"[cyan]信号总数 {overall['total']}｜已完成 {overall['completed']}｜"
        f"持仓中 {overall['holding']}｜数据缺失 {overall['missing_data']}[/cyan]"
    )
    if overall["completed"] == 0:
        console.print("[yellow]尚无已完成的信号样本,持有期满后再来跟踪[/yellow]")
        raise typer.Exit(code=0)
    console.print(
        f"总体胜率 {overall['win_rate']:.1%}｜单笔平均净收益 {overall['avg_net']:.2%}｜"
        f"中位数 {overall['median_net']:.2%}｜平均持有 {overall['avg_holding']:.1f} 天"
    )
    _print_table(monthly, "按信号月份体检(仅 completed)")


# ---------------------------------------------------------------- 策略回放 --
@app.command()
def replay(
    symbol: str = typer.Argument(..., help="A-share symbol, e.g. 600031"),
    start: str = typer.Option(..., help="Start date: YYYYMMDD"),
    end: str = typer.Option(..., help="End date: YYYYMMDD"),
    output: Path | None = typer.Option(None, help="Optional CSV of the daily detail"),
    # 信号参数默认值与 scan 完全一致,保证"榜单规则 = 回放规则"
    min_vol_ratio: float = typer.Option(2.0, min=0),
    high_window: int = typer.Option(20, min=5),
    hold_days: int = typer.Option(5, min=1),
    atr_mult: float = typer.Option(2.0, min=0, help="ATR stop multiple; 0 = time-exit only"),
    max_change: float = typer.Option(7.0, min=0, help="Entry-day change cap %% (0 disables)"),
    no_alignment: bool = typer.Option(False, "--no-alignment"),
    # 摩擦参数默认与 quant backtest 对齐
    commission: float = typer.Option(0.00025, min=0, help="Commission per side (万2.5)"),
    stamp_duty: float = typer.Option(0.0005, min=0, help="Stamp duty on sells"),
    slippage: float = typer.Option(0.001, min=0),
    price_limit: float = typer.Option(
        0, min=0, help="Limit %%: 0 = infer from symbol (10/20/30); other values override"
    ),
    refresh: bool = typer.Option(False, help="Force refetch from the provider and store"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Replay the breakout strategy on history with T+1/cost/limit constraints."""
    try:
        with _open_store(_resolve_db(db)) as store:
            daily = repository.daily_history(
                store, symbol, start, end, adjust="hfq", refresh=refresh
            )
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if len(daily) < high_window + 10:
        console.print(f"[yellow]{symbol} 区间日线过短（{len(daily)} 根）,无法生成指标[/yellow]")
        raise typer.Exit(code=1)
    frame = generate_signals(
        daily,
        hold_days=hold_days,
        atr_mult=atr_mult,
        high_window=high_window,
        min_vol_ratio=min_vol_ratio,
        require_alignment=not no_alignment,
        max_change_pct=max_change or None,
    )
    limit = price_limit if price_limit > 0 else price_limit_pct(symbol)
    result = simulate(
        frame,
        frame["signal"],
        commission_rate=commission,
        stamp_duty_rate=stamp_duty,
        slippage_rate=slippage,
        price_limit_pct=limit,
    )
    trades = extract_trades(result)
    n_signals = int(frame["entry"].sum())
    console.print(
        f"[cyan]{symbol}：{len(frame)} 个交易日,{n_signals} 次入场信号,"
        f"完整回合 {len(trades)} 笔(涨跌停按 {limit:.0f}% 推断)[/cyan]"
    )
    if not trades.empty:
        # 单笔净收益 = 毛收益 - 双边(佣金+滑点) - 卖出印花税,与引擎成本口径一致
        fee_load = 2 * (commission + slippage) + stamp_duty
        net = trades["gross_return"] - fee_load
        win_rate = float((net > 0).mean())
        avg_hold = trades["holding_days"].mean()
        console.print(
            f"胜率 {win_rate:.1%}｜单笔平均净收益 {net.mean():.2%}｜"
            f"最好 {net.max():.2%}｜最差 {net.min():.2%}｜平均持有 {avg_hold:.1f} 天"
        )
        _print_table(trades.head(10), "买卖回合(前 10 笔)")
    strategy_total = result["strategy_equity"].iloc[-1] - 1
    benchmark_total = result["benchmark_equity"].iloc[-1] - 1
    console.print(
        f"策略累计收益（含成本与交易约束）：{strategy_total:.2%}"
        f"｜同期基准：{benchmark_total:.2%}｜超额：{strategy_total - benchmark_total:+.2%}"
    )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        result.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存逐日明细：{output}[/green]")


# ---------------------------------------------------------------- 股票列表 --
@app.command()
def stocks(
    output: Path | None = typer.Option(None, help="Optional CSV output path"),
    max_age_days: int = typer.Option(
        7, min=0, help="Reuse the output file if younger than N days (0 always refreshes)"
    ),
    refresh: bool = typer.Option(False, help="Force refetch from the provider and store"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """A-share stock list: local DB first; fetch and store only on miss or --refresh."""
    if output is not None and output.exists() and max_age_days > 0 and not refresh:
        age_days = (time.time() - output.stat().st_mtime) / 86400
        if age_days <= max_age_days:
            frame = pd.read_csv(output, dtype={"symbol": str})
            console.print(f"[green]缓存 {len(frame)} 只（{age_days:.1f} 天前）：{output}[/green]")
            console.print(frame.head(10).to_string(index=False))
            return
    try:
        with _open_store(_resolve_db(db)) as store:
            frame = repository.stock_list(store, refresh=refresh)
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        frame.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存 {len(frame)} 只股票：{output}[/green]")
    else:
        console.print(f"[green]共获取 {len(frame)} 只股票[/green]")
    console.print(frame.head(10).to_string(index=False))


# ---------------------------------------------------------------- TTM 与增速 --
@app.command()
def growth(
    csv_file: Path | None = typer.Argument(None, exists=True, readable=True),
    symbol: str | None = typer.Option(
        None, "--symbol", "-s", help="Fetch from AkShare instead of a CSV"
    ),
    limit: int = typer.Option(12, min=5, help="Reporting periods to keep (TTM needs >= 5)"),
    refresh: bool = typer.Option(False, help="Force refetch from the provider (symbol mode)"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Single-quarter split, TTM and YoY/QoQ growth from cumulative reports."""
    frame = _load_financials(csv_file, symbol, yearly=False, limit=limit, db=db, refresh=refresh)
    result = add_yoy_qoq(add_ttm(single_quarter(frame)))
    columns = [
        "report_period",
        "report_type",
        "revenue_single",
        "net_profit_single",
        "revenue_ttm",
        "net_profit_ttm",
        "revenue_yoy",
        "net_profit_yoy",
        "revenue_qoq",
        "net_profit_qoq",
    ]
    columns = [column for column in columns if column in result.columns]
    _print_table(result[columns].tail(8), "TTM 与增速（小数口径）")


# ---------------------------------------------------------------- 估值分位 --
@app.command()
def valuation(
    csv_file: Path | None = typer.Argument(None, exists=True, readable=True),
    symbol: str | None = typer.Option(
        None, "--symbol", "-s", help="Fetch indicators from AkShare instead of a CSV"
    ),
    years: float | None = typer.Option(None, min=0.1, help="Limit history to the last N years"),
    output: Path | None = typer.Option(None, help="Save raw indicator CSV (symbol mode)"),
) -> None:
    """Current PE_TTM / PB / dv_ttm versus their historical percentiles.

    在线模式的 dv_ttm 由分红明细与不复权收盘价推导,接口不可用时自动省略;
    CSV 模式自带 dv_ttm 列同样可用。
    """
    if symbol is not None:
        if csv_file is not None:
            raise typer.BadParameter("CSV path and --symbol are mutually exclusive")
        try:
            indicators = AkShareProvider().valuation_indicators(symbol)
        except (ImportError, RuntimeError, ValueError) as exc:
            console.print(f"[red]数据获取失败：{exc}[/red]")
            raise typer.Exit(code=1) from exc
        if indicators.empty:
            console.print(f"[yellow]{symbol} 没有获取到估值数据,请检查代码是否正确[/yellow]")
            raise typer.Exit(code=1)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            indicators.to_csv(output, index=False, encoding="utf-8-sig")
            console.print(f"[green]已保存：{output}[/green]")
    elif csv_file is not None:
        indicators = pd.read_csv(csv_file)
    else:
        raise typer.BadParameter("provide either a CSV path or --symbol")
    min_date = None
    if years is not None:
        last = pd.to_datetime(indicators["date"]).max()
        # years 允许小数(--years 2.5),DateOffset(years=)只收 int;
        # 回看窗口用日均 365.25 天的 Timedelta 折算,精度对分位样本截取完全够用
        min_date = (last - pd.Timedelta(days=years * 365.25)).strftime("%Y-%m-%d")
    result = valuation_percentiles(indicators, min_date=min_date)
    if result.empty:
        console.print("[yellow]没有有效的估值样本[/yellow]")
        raise typer.Exit(code=1)
    _print_table(result, "估值历史分位（PE/PB 分位越低越便宜；股息率分位越高越便宜）")


# ---------------------------------------------------------------- 多因子排名 --
@app.command()
def rank(
    csv_file: Path = typer.Argument(..., exists=True, readable=True),
    weight: list[str] = typer.Option(
        ..., help="Factor weight, repeatable: --weight roe=0.6 --weight pe_ttm=-0.4"
    ),
    top: int = typer.Option(20, min=1, help="Show top N stocks"),
    industry_column: str = typer.Option("industry", help="Industry column for neutralization"),
    neutralize: bool = typer.Option(True, help="Industry-neutralize factors before scoring"),
) -> None:
    """Cross-sectional multi-factor ranking; negative weights favor small values."""
    weights = _parse_weights(weight)
    frame = pd.read_csv(csv_file, dtype={"symbol": str})
    try:
        scored = composite_score(
            frame, weights, industry_column=industry_column if neutralize else None
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _print_table(scored.head(top), f"多因子排名（前 {top}）")


# ---------------------------------------------------------------- 组合跟踪 --
@app.command()
def portfolio(
    holdings_csv: Path = typer.Argument(..., exists=True, readable=True),
    prices_csv: Path = typer.Argument(..., exists=True, readable=True),
) -> None:
    """Portfolio snapshot; prices with a date column also yield risk & attribution."""
    holdings = pd.read_csv(holdings_csv, dtype={"symbol": str})
    prices = pd.read_csv(prices_csv, dtype={"symbol": str})
    summary = None
    detail = None
    try:
        if "date" in prices.columns:
            latest = prices.sort_values("date").drop_duplicates("symbol", keep="last")
            snapshot = portfolio_snapshot(holdings, latest)
            summary, detail = risk_report(holdings, prices)
        else:
            snapshot = portfolio_snapshot(holdings, prices)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _print_table(snapshot, "组合持仓")
    # summary 与 detail 只在"价格带日期列"的分支成对赋值;
    # 双条件守卫既符合实际语义,也让 Pylance 把 detail 一并收窄为 DataFrame
    if summary is not None and detail is not None:
        console.print(
            f"累计收益：{summary['cumulative_return']:.2%}　"
            f"年化波动：{summary['annual_volatility']:.2%}　"
            f"最大回撤：{summary['max_drawdown']:.2%}　"
            f"集中度 HHI：{summary['concentration_hhi']:.3f}"
        )
        _print_table(detail, "收益归因（算术贡献）")


# ---------------------------------------------------------------- 实盘台账 --
account_app = typer.Typer(help="实盘台账:现金、持仓与成交流水")
app.add_typer(account_app, name="account")


@account_app.command("init")
def account_init(
    cash: float = typer.Option(..., min=0, help="Initial cash (CNY)"),
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
    force: bool = typer.Option(False, help="Overwrite an existing ledger"),
) -> None:
    """开户:初始化现金(台账已存在时需 --force 覆盖)。"""
    if state.exists() and not force:
        console.print(f"[red]台账已存在：{state}，覆盖请加 --force[/red]")
        raise typer.Exit(code=1)
    Ledger(cash=cash).save(state)
    console.print(f"[green]已开户：现金 {cash:,.2f} 元 → {state}[/green]")


@account_app.command("show")
def account_show(
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
) -> None:
    """查看现金与持仓(成本口径,不含最新市值)。"""
    ledger = _load_ledger(state)
    console.print(f"可用现金：[bold]{ledger.cash:,.2f}[/bold] 元")
    if not ledger.positions:
        console.print("[yellow]当前无持仓[/yellow]")
        return
    frame = pd.DataFrame(ledger.positions)
    frame["cost_value"] = frame["shares"] * frame["cost_price"]
    columns = [
        column
        for column in ("symbol", "shares", "cost_price", "buy_fee", "cost_value")
        if column in frame.columns
    ]
    _print_table(frame[columns], f"持仓（成本合计 {frame['cost_value'].sum():,.2f} 元）")


@account_app.command("fill")
def account_fill(
    side: str = typer.Argument(..., help="buy or sell"),
    symbol: str = typer.Argument(..., help="6-digit stock symbol"),
    shares: int = typer.Argument(..., min=1, help="Shares (buys must be whole lots of 100)"),
    price: float = typer.Argument(..., min=0.01, help="Fill price"),
    day: str | None = typer.Option(None, "--date", help="Trade date YYYY-MM-DD, default today"),
    fee: float | None = typer.Option(None, min=0, help="Actual fee, default estimated by rules"),
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
) -> None:
    """录入实际成交:券商 App 下单后回填,更新现金与持仓。"""
    ledger = _load_ledger(state)
    try:
        transaction = ledger.record_fill(
            side=side, symbol=symbol, shares=shares, price=price, day=day, fee=fee
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    ledger.save(state)
    console.print(
        f"[green]已记录 {side} {symbol} {shares} 股 @{price}，"
        f"费用 {transaction['fee']:.2f} 元[/green]"
    )
    console.print(f"现金余额：{transaction['cash_after']:,.2f} 元")
    if "realized_pnl" in transaction:
        console.print(f"已实现净利（含双边费用）：{transaction['realized_pnl']:,.2f} 元")


@account_app.command("history")
def account_history(
    limit: int = typer.Option(20, min=1, help="Show the most recent N fills"),
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
) -> None:
    """成交流水(最近 N 笔,含费用与已实现净利)。"""
    ledger = _load_ledger(state)
    if not ledger.transactions:
        console.print("[yellow]暂无成交记录[/yellow]")
        return
    _print_table(pd.DataFrame(ledger.transactions).tail(limit), f"成交流水（最近 {limit} 笔）")


# ---------------------------------------------------------------- 每日计划 --
@app.command()
def plan(
    prices_csv: Path = typer.Argument(..., exists=True, readable=True),
    candidates: Path | None = typer.Option(
        None, exists=True, readable=True, help="Buy-candidate cross-section CSV (needs close)"
    ),
    weight: list[str] = typer.Option(
        None, help="Factor weight, repeatable: --weight roe=0.6 --weight pe_ttm=-0.4"
    ),
    max_positions: int = typer.Option(5, min=1, help="Maximum number of holdings"),
    stop_loss: float = typer.Option(0.08, min=0, help="Stop-loss threshold (0.08 = -8%)"),
    take_profit: float = typer.Option(0.20, min=0, help="Take-profit threshold (0.20 = +20%)"),
    industry_column: str = typer.Option("industry", help="Industry column for neutralization"),
    neutralize: bool = typer.Option(True, help="Industry-neutralize factors before scoring"),
    sell_weak: float | None = typer.Option(
        None,
        "--sell-weak",
        help="Also sell holdings whose score ranks in the bottom X fraction (0.5 = bottom 50%)",
    ),
    day: str | None = typer.Option(None, "--date", help="Plan date YYYY-MM-DD, default today"),
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
) -> None:
    """每日决策计划:结合台账给出卖出/买入建议(止损止盈、评分偏弱、T+1、整手、费用)。"""
    ledger = _load_ledger(state)
    prices = pd.read_csv(prices_csv, dtype={"symbol": str})
    if "date" in prices.columns:
        prices = prices.sort_values("date").drop_duplicates("symbol", keep="last")
    weights = _parse_weights(weight or [])
    frame = None
    if candidates is not None:
        if not weights:
            raise typer.BadParameter("--candidates requires at least one --weight")
        frame = pd.read_csv(candidates, dtype={"symbol": str})
    try:
        result = generate_plan(
            ledger,
            prices,
            frame,
            weights=weights or None,
            max_positions=max_positions,
            stop_loss=stop_loss,
            take_profit=take_profit,
            industry_column=industry_column,
            neutralize=neutralize,
            plan_day=day,
            quality_sell_pct=sell_weak,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not result["snapshot"].empty:
        _print_table(result["snapshot"], "持仓快照")
    if result["sells"]:
        _print_table(pd.DataFrame(result["sells"]), "卖出建议（止损/止盈/评分偏弱，受 T+1 约束）")
    else:
        console.print("[green]无卖出建议[/green]")
    if result["buys"]:
        _print_table(pd.DataFrame(result["buys"]), "买入建议（整手、预算等额分配）")
    else:
        console.print("[yellow]无买入建议（无候选/无空槽/预算不足）[/yellow]")
    console.print(
        f"现金：{result['cash_before']:,.2f} → 预估 {result['cash_after_estimate']:,.2f} 元，"
        f"剩余槽位 {result['slots']}"
    )


# ---------------------------------------------------------------- 策略模块 --
strategy_app = typer.Typer(help="策略模块:注册表 / 历史回放评估 / 多策略对比")
app.add_typer(strategy_app, name="strategy")


@strategy_app.command("list")
def strategy_list() -> None:
    """列出已注册策略模块(每个策略一个模块,经 registry 统一入口)。"""
    _print_table(pd.DataFrame(list_strategies()), "已注册策略")


def _replay_or_exit(
    name: str,
    params: dict,
    start: str,
    end: str,
    *,
    cash: float,
    max_positions: int,
    stop_loss: float,
    take_profit: float,
    rebalance_days: int,
    universe: str | None,
    benchmark: str | None,
    db: Path | None,
    dividends: bool = True,
) -> dict:
    try:
        strategy = get_strategy(name, params)
    except (ValueError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    symbols = [item.strip() for item in universe.split(",") if item.strip()] if universe else None
    with _open_store(_resolve_db(db)) as store:
        try:
            return portfolio_replay(
                store,
                strategy,
                start=start,
                end=end,
                cash=cash,
                max_positions=max_positions,
                stop_loss=stop_loss,
                take_profit=take_profit,
                rebalance_days=rebalance_days,
                universe=symbols,
                benchmark=benchmark,
                dividends=dividends,
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc


@strategy_app.command("evaluate")
def strategy_evaluate(
    name: str = typer.Argument(..., help="Registered strategy name, e.g. factor_rank"),
    start: str = typer.Option(..., help="Start date YYYY-MM-DD"),
    end: str = typer.Option(..., help="End date YYYY-MM-DD"),
    param: list[str] = typer.Option(None, "--param", help="Strategy param k=v, repeatable"),
    weight: list[str] = typer.Option(None, "--weight", help="Factor weight for factor_rank"),
    cash: float = typer.Option(100000, min=1, help="Initial cash"),
    max_positions: int = typer.Option(5, min=1, help="Maximum holdings"),
    stop_loss: float = typer.Option(0.08, min=0, help="Stop-loss threshold"),
    take_profit: float = typer.Option(0.20, min=0, help="Take-profit threshold"),
    rebalance_days: int = typer.Option(5, min=1, help="Rebalance every N trading days"),
    universe: str | None = typer.Option(None, help="Comma-separated symbols (default full market)"),
    benchmark: str | None = typer.Option(None, help="Benchmark symbol for excess return"),
    dividends: bool = typer.Option(
        True, "--dividends/--no-dividends", help="Credit cash dividends and dividend tax"
    ),
    output: Path | None = typer.Option(None, help="Optional NAV CSV output path"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """单策略历史回放:T+1 次日开盘撮合,含分红/红利税/止损止盈,输出净值/回合/指标。"""
    params = _parse_params(param or [])
    if weight:
        params["weights"] = _parse_weights(weight)
    result = _replay_or_exit(
        name,
        params,
        start,
        end,
        cash=cash,
        max_positions=max_positions,
        stop_loss=stop_loss,
        take_profit=take_profit,
        rebalance_days=rebalance_days,
        universe=universe,
        benchmark=benchmark,
        db=db,
        dividends=dividends,
    )
    metrics = pd.DataFrame([result["metrics"]])
    _print_table(metrics, f"{name} 评估指标({start} ~ {end})")
    if not result["trades"].empty:
        _print_table(result["trades"].tail(10), "最近回合(净盈亏含双边费用)")
    if output is not None:
        result["nav"].to_csv(output, index=False)
        console.print(f"[green]净值已保存:{output}[/green]")


@strategy_app.command("compare")
def strategy_compare(
    names: str = typer.Argument("factor_rank,momentum", help="Comma-separated strategy names"),
    start: str = typer.Option(..., help="Start date YYYY-MM-DD"),
    end: str = typer.Option(..., help="End date YYYY-MM-DD"),
    param: list[str] = typer.Option(None, "--param", help="Shared param k=v, repeatable"),
    cash: float = typer.Option(100000, min=1, help="Initial cash"),
    max_positions: int = typer.Option(5, min=1, help="Maximum holdings"),
    rebalance_days: int = typer.Option(5, min=1, help="Rebalance every N trading days"),
    universe: str | None = typer.Option(None, help="Comma-separated symbols (default full market)"),
    benchmark: str | None = typer.Option(None, help="Benchmark symbol for excess return"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """多策略同区间对比:统一指标口径,按夏普降序排名。"""
    params = _parse_params(param or [])
    rows = []
    for name in [item.strip() for item in names.split(",") if item.strip()]:
        result = _replay_or_exit(
            name,
            dict(params),
            start,
            end,
            cash=cash,
            max_positions=max_positions,
            stop_loss=0.08,
            take_profit=0.20,
            rebalance_days=rebalance_days,
            universe=universe,
            benchmark=benchmark,
            db=db,
        )
        rows.append({"strategy": name, **result["metrics"]})
    frame = pd.DataFrame(rows).sort_values("sharpe", ascending=False, na_position="last")
    _print_table(frame, f"策略对比({start} ~ {end},按夏普降序)")


@strategy_app.command("picks")
def strategy_picks_cmd(
    names: str = typer.Argument(
        "factor_rank,momentum,ma_cross", help="Comma-separated strategy names"
    ),
    top: int = typer.Option(10, min=1, max=100, help="Entries per strategy"),
    lookback: int = typer.Option(120, min=21, help="Momentum lookback (trading days)"),
    weight: list[str] = typer.Option(None, "--weight", help="Factor weight for factor_rank"),
    refresh: bool = typer.Option(False, "--refresh", help="Force recompute and overwrite today"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """按策略选股:同日同参数直接读归档,--refresh 强制重算;结果逐日留痕。"""
    weights = _parse_weights(weight) if weight else None
    with _open_store(_resolve_db(db)) as store:
        for name in [item.strip() for item in names.split(",") if item.strip()]:
            try:
                result = strategy_picks(
                    store, name, top=top, weights=weights, lookback=lookback, refresh=refresh
                )
            except ValueError as exc:
                raise typer.BadParameter(str(exc)) from exc
            source = "归档" if result["cached"] else "新算"
            title = (
                f"{name} 选股({result['day']} · {source} {result['created_at'] or ''}"
                f" · 股票池 {result['universe_size']})"
            )
            if not result["entries"]:
                console.print(f"[yellow]{title}:当前无推荐[/yellow]")
                continue
            _print_table(pd.DataFrame(result["entries"]), title)


@strategy_app.command("history")
def strategy_history_cmd(
    strategy: str | None = typer.Option(None, "--strategy", "-n", help="Filter by strategy"),
    start: str | None = typer.Option(None, help="Start day YYYY-MM-DD"),
    end: str | None = typer.Option(None, help="End day YYYY-MM-DD"),
    limit: int = typer.Option(100, min=1, help="Maximum rows"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """查看逐日归档的历史选股记录(strategy_picks),供再分析与策略对比。"""
    with _open_store(_resolve_db(db)) as store:
        frame = store.picks_history(strategy, start, end, limit)
    if frame.empty:
        console.print("[yellow]暂无归档记录,先执行 quant strategy picks[/yellow]")
        return
    columns = [
        column
        for column in (
            "day", "strategy", "rank", "symbol", "name", "score", "close",
            "industry", "reason", "created_at",
        )
        if column in frame.columns
    ]
    _print_table(frame[columns], f"历史选股记录({len(frame)} 行,按日倒序)")


# ---------------------------------------------------------------- 全市场横截面 --
@app.command()
def cross_section(
    period: str | None = typer.Option(
        None, help="Reporting period YYYYMMDD, e.g. 20250930 (fundamentals cross-section)"
    ),
    spot: bool = typer.Option(False, help="Today's market snapshot instead of a period"),
    output: Path | None = typer.Option(None, help="Optional CSV output path"),
    refresh: bool = typer.Option(False, help="Force refetch from the provider and store"),
    db: Path | None = typer.Option(None, "--db", help="SQLite database path"),
) -> None:
    """Full-market cross-section from the local DB (fetch and store on miss/--refresh)."""
    if spot and period is not None:
        raise typer.BadParameter("--period and --spot are mutually exclusive")
    try:
        # 显式三分支:elif 的 not-None 判断同时承担"两者皆空"拒绝,
        # 并让 Pylance 在该分支把 period 收窄为 str(跨守卫的隐式合取推不出来)
        with _open_store(_resolve_db(db)) as store:
            if spot:
                frame = repository.market_snapshot(store, refresh=refresh)
            elif period is not None:
                frame = repository.cross_section(store, period, refresh=refresh)
            else:
                raise typer.BadParameter("provide either --period YYYYMMDD or --spot")
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if frame.empty:
        console.print("[yellow]没有获取到数据,请检查报告期是否正确[/yellow]")
        raise typer.Exit(code=1)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        frame.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存 {len(frame)} 只股票：{output}[/green]")
    else:
        console.print(f"[green]共 {len(frame)} 只股票[/green]")
    console.print(frame.head(10).to_string(index=False))


# ---------------------------------------------------------------- 数据入库 --
ingest_app = typer.Typer(help="数据入库:股票 / 财务 / 日线 / 快照 / 交易日历 → 本地 SQLite")
app.add_typer(ingest_app, name="ingest")


def _open_store(db: Path) -> Store:
    """打开(必要时创建并迁移)本地数据库。"""
    return Store(db)


def _run_ingest(func, *args, **kwargs) -> dict:
    """统一执行入库函数:数据源失败给友好提示,返回摘要 dict。"""
    try:
        return func(*args, **kwargs)
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]入库失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc


@ingest_app.command("stocks")
def ingest_stocks(
    archive: bool = typer.Option(
        False, "--archive", help="Also archive today's universe into symbols_history"
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """股票列表入库:身份 + 当日名称/ST 属性;--archive 归档当日股票池。"""
    with _open_store(db) as store:
        summary = _run_ingest(ingest_ops.ingest_stocks, store, AkShareProvider(), archive=archive)
    console.print(
        f"[green]股票列表入库：共 {summary['total']} 只,新增身份 {summary['new_symbols']},"
        f"归档 {summary['archived']} 行[/green]"
    )


@ingest_app.command("calendar")
def ingest_calendar(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """交易日历入库(T+1 判定与日线缺口检查的基准,建议先执行一次)。"""
    with _open_store(db) as store:
        summary = _run_ingest(ingest_ops.ingest_calendar, store, AkShareProvider())
    console.print(
        f"[green]交易日历入库：{summary['total']} 个交易日"
        f"({summary['start']} ~ {summary['end']})[/green]"
    )


@ingest_app.command("earnings")
def ingest_earnings(
    period: str | None = typer.Option(None, help="Reporting period YYYYMMDD, e.g. 20250930"),
    backfill: str | None = typer.Option(
        None, help="Year range to backfill quarterly, e.g. 2018-2025"
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """财务横截面入库(一次请求全市场);同一报告期数值变化自动追加新版本。"""
    if (period is None) == (backfill is None):
        raise typer.BadParameter("provide exactly one of --period or --backfill")
    if period is not None:
        if len(period) != 8 or not period.isdigit():
            raise typer.BadParameter("--period must use YYYYMMDD format")
        periods = [period]
    else:
        first, separator, last = backfill.partition("-")
        if not separator or not (first.isdigit() and last.isdigit()) or int(first) > int(last):
            raise typer.BadParameter("--backfill must look like 2018-2025")
        periods = ingest_ops.quarter_periods(range(int(first), int(last) + 1))
    with _open_store(db) as store:
        summary = _run_ingest(ingest_ops.ingest_earnings, store, AkShareProvider(), periods)
    console.print(
        f"[green]财务入库：{summary['periods']} 个报告期,新增版本 {summary['inserted']} 行[/green]"
    )
    if summary["empty_periods"]:
        console.print(f"[yellow]无数据报告期：{', '.join(summary['empty_periods'])}[/yellow]")
    if summary["failed_periods"]:
        console.print(
            f"[red]失败报告期：{', '.join(summary['failed_periods'])}(详见 quant db issues)[/red]"
        )


@ingest_app.command("daily")
def ingest_daily(
    symbol: list[str] = typer.Option(None, "--symbol", "-s", help="Symbol, repeatable"),
    all_symbols: bool = typer.Option(False, "--all", help="All symbols in the local database"),
    retry_failed: bool = typer.Option(
        False, "--retry-failed", help="Only retry symbols with unresolved fetch failures"
    ),
    start: str | None = typer.Option(None, help="Start date YYYYMMDD (first ingest per symbol)"),
    end: str | None = typer.Option(None, help="End date YYYYMMDD, default today"),
    adjust: str = typer.Option("both", help="raw / hfq / both (default both)"),
    pause: float = typer.Option(0.3, min=0, help="Seconds between per-symbol requests"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """日线增量入库:按股×口径断点续传,失败留痕,--retry-failed 一键补漏。"""
    if sum([bool(symbol), all_symbols, retry_failed]) != 1:
        raise typer.BadParameter("provide exactly one of --symbol / --all / --retry-failed")
    with _open_store(db) as store:
        symbols = symbol
        if all_symbols:
            symbols = store.universe_asof(pd.Timestamp.now().strftime("%Y-%m-%d"))
            if not symbols:
                console.print("[red]库内没有股票,请先 quant ingest stocks --archive[/red]")
                raise typer.Exit(code=1)
        if retry_failed:
            issues = store.issues(status="unresolved")
            retryable = issues[
                (issues["dataset"] == "daily_prices") & (issues["issue_type"] == "fetch_failed")
            ]
            symbols = sorted(retryable["symbol"].dropna().unique())
            if not symbols:
                console.print("[green]没有待补漏的失败股票[/green]")
                return
            console.print(f"[cyan]补漏 {len(symbols)} 只失败股票[/cyan]")
        summary = _run_ingest(
            ingest_ops.ingest_daily,
            store,
            AkShareProvider(),
            symbols,
            start=start,
            end=end,
            adjust=adjust,
            pause=pause,
        )
    if summary.get("interrupted"):
        console.print("[yellow]已中断,进度已保存,重跑同一命令自动续传[/yellow]")
    console.print(
        f"[green]日线入库：{len(summary['succeeded'])}/{summary['symbols']} 只成功,"
        f"写入 {summary['rows']} 行[/green]"
    )
    if summary["failed"]:
        preview = ", ".join(summary["failed"][:10])
        console.print(
            f"[yellow]失败 {len(summary['failed'])} 只：{preview}"
            "(quant ingest daily --retry-failed 一键补漏)[/yellow]"
        )


@ingest_app.command("catchup")
def ingest_catchup(
    days: int = typer.Option(10, min=1, help="Look back N calendar days for gaps (default 10)"),
    end: str | None = typer.Option(None, help="Window end YYYYMMDD, default today"),
    workers: int = typer.Option(4, min=1, max=16, help="Parallel fetch worker threads"),
    pause: float = typer.Option(0.3, min=0, help="Min seconds between requests (global)"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """补齐最近几天漏更的日线:只取有缺口的股票,已跟上的直接跳过。

    先刷新股票列表(带归档)与交易日历,再对照日历找窗口内缺口并行补取,
    最后抓今日快照。与常驻采集器共用 PID 守卫,互斥,不会双写日线。
    """
    try:
        with collect_service.process_guard(db), _open_store(db) as store:
            provider = AkShareProvider()
            today = pd.Timestamp.now().strftime("%Y-%m-%d")
            for label, func, kwargs in (
                ("股票列表", ingest_ops.ingest_stocks, {"archive": True}),
                ("交易日历", ingest_ops.ingest_calendar, {}),
            ):
                try:
                    func(store, provider, **kwargs)
                except Exception as exc:
                    console.print(f"[yellow]{label}更新失败:{exc},用库内已有数据继续[/yellow]")
            symbols = store.universe_asof(today)
            if not symbols:
                console.print("[red]库内没有股票池,请先 quant ingest stocks --archive[/red]")
                raise typer.Exit(code=1)
            summary = _run_ingest(
                collect_ops.collect_catchup,
                store,
                provider,
                symbols,
                days=days,
                end=end,
                workers=workers,
                interval=pause,
            )
            window = summary["window"]
            console.print(
                f"窗口 {window[0]} ~ {window[1]}:检查 {summary['checked']} 只,"
                f"缺口 {len(summary['gap_symbols'])} 只,无历史 {len(summary['no_history'])} 只"
            )
            fetch = summary["fetch"]
            if fetch is None:
                console.print("[green]窗口内没有缺口,日线已是最新[/green]")
            else:
                if fetch["interrupted"]:
                    console.print("[yellow]已中断,进度已保存,重跑同一命令自动续传[/yellow]")
                console.print(
                    f"[green]补取 {len(fetch['succeeded'])}/{fetch['symbols']} 只成功,"
                    f"写入 {fetch['rows']} 行[/green]"
                )
                if fetch["failed"]:
                    preview = ", ".join(fetch["failed"][:10])
                    console.print(
                        f"[yellow]失败 {len(fetch['failed'])} 只:{preview}"
                        "(quant ingest daily --retry-failed 补漏)[/yellow]"
                    )
            if summary["no_history"]:
                console.print(
                    f"[yellow]{len(summary['no_history'])} 只库内无历史,"
                    "用 quant ingest daily --all --start 19901219 补全[/yellow]"
                )
            if summary["remaining"]:
                total = sum(len(days_left) for days_left in summary["remaining"].values())
                console.print(
                    f"[yellow]仍有 {total} 个缺口(停牌或取数失败),"
                    "quant db verify --online 可与接口比对确认[/yellow]"
                )
            elif not summary["no_history"]:
                console.print("[green]窗口缺口已补齐,quant db verify 可校验并标记完整[/green]")
            if end is None or end == today.replace("-", ""):
                try:
                    snapshot = ingest_ops.ingest_snapshot(store, provider)
                    console.print(
                        f"[green]快照：{snapshot['date']} 共 {snapshot['total']} 只[/green]"
                    )
                except Exception as exc:
                    console.print(f"[yellow]快照失败:{exc}(quant ingest snapshot 重试)[/yellow]")
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        console.print("[yellow]已中断,进度已保存,重跑同一命令自动续传[/yellow]")


@ingest_app.command("snapshot")
def ingest_snapshot(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """当日收盘快照入库(PE/PB/换手率/市值等横截面字段,历史只能逐日积累)。"""
    with _open_store(db) as store:
        summary = _run_ingest(ingest_ops.ingest_snapshot, store, AkShareProvider())
    console.print(f"[green]快照入库：{summary['date']} 共 {summary['total']} 只[/green]")


@ingest_app.command("dividends")
def ingest_dividends(
    symbol: list[str] = typer.Option(None, "--symbol", "-s", help="Symbol, repeatable"),
    all_symbols: bool = typer.Option(False, "--all", help="All symbols in the local database"),
    retry_failed: bool = typer.Option(
        False, "--retry-failed", help="Only retry symbols with unresolved fetch failures"
    ),
    pause: float = typer.Option(0.3, min=0, help="Seconds between per-symbol requests"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """分红送转事件入库(回放计分红/红利税的数据前提);幂等,重跑自动跳过未变事件。"""
    if sum([bool(symbol), all_symbols, retry_failed]) != 1:
        raise typer.BadParameter("provide exactly one of --symbol / --all / --retry-failed")
    try:
        # 分红专属守卫(dividends.pid):同类互斥,与日线采集可并行(写不同表/任务集)
        guard = collect_service.process_guard(db, pidfile_name="dividends.pid")
        with guard, _open_store(db) as store:
            symbols = symbol
            if all_symbols:
                symbols = store.universe_asof(pd.Timestamp.now().strftime("%Y-%m-%d"))
                if not symbols:
                    console.print("[red]库内没有股票,请先 quant ingest stocks --archive[/red]")
                    raise typer.Exit(code=1)
            if retry_failed:
                issues = store.issues(status="unresolved")
                retryable = issues[
                    (issues["dataset"] == "dividends") & (issues["issue_type"] == "fetch_failed")
                ]
                symbols = sorted(retryable["symbol"].dropna().unique())
                if not symbols:
                    console.print("[green]没有待补漏的失败股票[/green]")
                    return
                console.print(f"[cyan]补漏 {len(symbols)} 只失败股票[/cyan]")
            summary = _run_ingest(
                ingest_ops.ingest_dividends, store, AkShareProvider(), symbols, pause=pause
            )
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if summary.get("interrupted"):
        console.print("[yellow]已中断,重跑同一命令幂等续传(未变事件自动跳过)[/yellow]")
    console.print(
        f"[green]分红入库：{len(summary['succeeded'])}/{summary['symbols']} 只成功,"
        f"新增/更新 {summary['rows']} 条事件[/green]"
    )
    if summary["failed"]:
        preview = ", ".join(summary["failed"][:10])
        console.print(
            f"[yellow]失败 {len(summary['failed'])} 只：{preview}"
            "(quant ingest dividends --retry-failed 一键补漏)[/yellow]"
        )


# ---------------------------------------------------------------- 数据库管理 --
db_app = typer.Typer(help="数据库管理:覆盖状态 / 质量问题 / 台账镜像 / 备份 / 数据版本")
app.add_typer(db_app, name="db")


@db_app.command("init")
def db_init(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """建库建表:创建数据库文件并执行全部建表迁移(幂等,已存在则只补迁移)。"""
    existed = db.exists()
    with _open_store(db) as store:
        status = store.status()
    action = "已存在,迁移检查完成" if existed else "已创建"
    console.print(
        f"[green]数据库{action}：{db}"
        f"(schema v{status['schema_version']},共 {len(status['row_counts'])} 张表)[/green]"
    )


@db_app.command("status")
def db_status(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """各表行数、行情/快照覆盖区间、未解决质量问题与库大小。"""
    if not db.exists():
        console.print(f"[yellow]数据库不存在：{db},请先 quant ingest stocks[/yellow]")
        raise typer.Exit(code=1)
    with _open_store(db) as store:
        status = store.status()
    console.print(
        f"数据库：{status['path']}({status['size_bytes'] / 1e6:.2f} MB,"
        f"schema v{status['schema_version']},未解决 issue {status['unresolved_issues']})"
    )
    frame = pd.DataFrame(
        [{"table": table, "rows": count} for table, count in status["row_counts"].items()]
    )
    _print_table(frame, "各表行数")
    coverage = pd.DataFrame(
        [{"table": table, **span} for table, span in status["coverage"].items()]
    )
    _print_table(coverage, "覆盖区间")
    if status["verified_until"]:
        console.print(
            f"[green]日线已验证完整至 {status['verified_until']}(quant db verify 标记)[/green]"
        )
    else:
        console.print("[yellow]日线尚未做过完整性校验(quant db verify)[/yellow]")


@db_app.command("issues")
def db_issues(
    symbol: str | None = typer.Option(None, "--symbol", "-s", help="Filter by symbol"),
    status: str | None = typer.Option(None, help="unresolved / resolved / ignored"),
    limit: int = typer.Option(50, min=1, help="Show the most recent N issues"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """数据质量隔离清单(异常不删除、不静默修正,留痕供人工判断)。"""
    with _open_store(db) as store:
        frame = store.issues(symbol=symbol, status=status)
    if frame.empty:
        console.print("[green]没有匹配的质量问题[/green]")
        return
    _print_table(frame.head(limit), f"数据质量问题（最近 {limit} 条）")


@db_app.command("ignore")
def db_ignore(
    issue_type: str | None = typer.Option(
        None, "--type", "-t", help="Issue type, e.g. revision / fetch_failed / invalid_rows"
    ),
    symbol: str | None = typer.Option(None, "--symbol", "-s", help="Exact symbol"),
    prefix: str | None = typer.Option(None, "--prefix", help="Symbol prefix, e.g. 920 (BSE)"),
    dataset: str | None = typer.Option(None, "--dataset", help="Dataset, e.g. daily_prices"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview matched count, no change"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """批量忽略已确认无害的质量问题(按类型/代码前缀等),降低未解决计数。"""
    with _open_store(db) as store:
        try:
            count = store.ignore_issues(
                issue_type=issue_type,
                symbol=symbol,
                symbol_prefix=prefix,
                dataset=dataset,
                dry_run=dry_run,
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    if dry_run:
        console.print(
            f"[cyan]预览:匹配 {count} 条未解决问题(未修改),去掉 --dry-run 执行忽略[/cyan]"
        )
    else:
        console.print(f"[green]已忽略 {count} 条质量问题(status=ignored)[/green]")


@db_app.command("verify")
def db_verify(
    start: str | None = typer.Option(None, help="Start YYYYMMDD, default earliest daily date"),
    end: str | None = typer.Option(None, help="End YYYYMMDD, default latest trading day"),
    symbol: list[str] = typer.Option(None, "--symbol", "-s", help="Only these symbols, repeatable"),
    online: bool = typer.Option(False, "--online", help="Compare against the API (gaps + sample)"),
    sample: int = typer.Option(20, min=0, help="Clean-symbol online sample size, 0 = all (slow)"),
    repair: bool = typer.Option(
        False, "--repair", help="Fix missing/mismatched with API data (needs --online)"
    ),
    pause: float = typer.Option(0.3, min=0, help="Seconds between online comparison requests"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """日线完整性校验:日历缺口 + 可选在线比对,通过即标记"完整至某日"。"""
    if repair and not online:
        raise typer.BadParameter("--repair requires --online")
    if not db.exists():
        console.print(f"[yellow]数据库不存在：{db},请先 quant ingest stocks[/yellow]")
        raise typer.Exit(code=1)

    def _progress(done, total, symbol):
        if done % 50 == 0 or done == total:
            console.print(f"[dim]在线比对 {done}/{total}({symbol})…[/dim]")

    # 在线比对要拉接口,与常驻采集互斥(避免双写/互相限流);离线只读库,可并行。
    guard = collect_service.process_guard(db) if online else nullcontext()
    try:
        with guard, _open_store(db) as store:
            result = _run_ingest(
                verify_ops.verify_daily,
                store,
                AkShareProvider() if online else None,
                start=start,
                end=end,
                symbols=symbol or None,
                online=online,
                sample=sample,
                repair=repair,
                pause=pause,
                progress=_progress if online else None,
            )
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"窗口 {result['start']} ~ {result['end']}:检查 {result['checked']} 只,"
        f"模式 {result['mode']}"
    )
    if result["online_checked"]:
        console.print(
            f"在线比对 {result['online_checked']} 只,"
            f"确认真实无数据 {result['confirmed_absent_days']} 天,修复 {result['repaired']} 只"
        )
        if result["online_failed"]:
            preview = ", ".join(result["online_failed"][:10])
            console.print(
                f"[yellow]比对取数失败 {len(result['online_failed'])} 只:{preview}[/yellow]"
            )
    if result["gaps"]:
        frame = pd.DataFrame(
            [
                {"symbol": sym, "missing_days": len(days), "preview": ", ".join(days[:5])}
                for sym, days in list(result["gaps"].items())[:20]
            ]
        )
        _print_table(frame, f"日线缺口（共 {result['gap_count']} 天,展示前 20 只）")
    if result["no_history_count"]:
        console.print(
            f"[yellow]{result['no_history_count']} 只库内无历史"
            "(quant ingest daily --all --start 19901219 补全)[/yellow]"
        )
    if result["mismatches"]:
        _print_table(
            pd.DataFrame(result["mismatches"]),
            f"与接口差异（共 {result['mismatch_count']} 处,展示前 20 处）",
        )
    if result["status"] == "complete":
        console.print(
            f"[green]已标记:日线数据完整至 {result['end']}"
            f"(校验 #{result['verify_id']},{result['mode']} 模式)[/green]"
        )
    else:
        console.print(
            f"[yellow]未标记完整:缺口 {result['gap_count']} 天,"
            f"无历史 {result['no_history_count']} 只,差异 {result['mismatch_count']} 处。"
            "只补近期用 quant ingest catchup;"
            "全量逐股校验并修复用 quant db verify --online --sample 0 --repair[/yellow]"
        )
        raise typer.Exit(code=1)


@db_app.command("sync-ledger")
def db_sync_ledger(
    state: Path = typer.Option(_DEFAULT_STATE, "--state", help="Ledger file path"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """ledger.json → fills 镜像(幂等):JSON 仍是真源,资金按整数分入库。"""
    ledger = _load_ledger(state)
    with _open_store(db) as store:
        summary = ingest_ops.sync_ledger(store, ledger, state.stem)
    console.print(
        f"[green]台账镜像：新增 {summary['synced']} 笔,跳过 {summary['skipped']} 笔,"
        f"现金 {summary['cash_fen'] / 100:,.2f} 元[/green]"
    )


@db_app.command("backup")
def db_backup(
    dest: Path | None = typer.Option(None, help="Destination .db path (Backup API)"),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """在线备份(WAL 模式下不能只复制 .db 文件,须走 Backup API)。"""
    if not db.exists():
        console.print(f"[red]数据库不存在：{db}[/red]")
        raise typer.Exit(code=1)
    if dest is None:
        stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
        dest = Path("data/backtest/backups") / f"backup_{stamp}.db"
    with _open_store(db) as store:
        store.backup(dest)
    console.print(f"[green]已备份：{dest}[/green]")


@db_app.command("manifest")
def db_manifest(
    snapshot: bool = typer.Option(
        False, "--snapshot", help="Also save a full database copy for reproducibility"
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """数据版本指纹(行数/区间/内容哈希);回测前打点,--snapshot 保留可复现副本。"""
    with _open_store(db) as store:
        manifest_id = store.make_manifest(snapshot=snapshot)
        row = store.manifest(manifest_id)
    console.print(f"[green]数据版本 #{manifest_id}：{row['content_hash'][:16]}…[/green]")
    if row["snapshot_path"]:
        console.print(f"快照副本：{row['snapshot_path']}")


# ---------------------------------------------------------------- 后台采集 --
collect_app = typer.Typer(help="后台采集器:多线程日线增量 / 数据源轮询 / 全局限速 / 常驻轮询")
app.add_typer(collect_app, name="collect")


@collect_app.command("run")
def collect_run(
    once: bool = typer.Option(False, "--once", help="Run a single cycle then exit"),
    interval: int = typer.Option(1800, min=1, help="Seconds between collection cycles"),
    workers: int = typer.Option(4, min=1, max=16, help="Parallel fetch worker threads"),
    pause: float = typer.Option(0.3, min=0, help="Min seconds between requests (global)"),
    start: str = typer.Option(
        "19901219", help="History anchor for symbols without local data (YYYYMMDD)"
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """常驻采集循环:股票/日历每日一次,每轮并行日线增量 + 收盘快照。

    单步失败只打印并等下一轮重试,绝不因一次限流退出;
    Ctrl-C / SIGTERM 干净退出,进度已保存,重启自动续传。
    """
    last_day = None
    try:
        with collect_service.process_guard(db):
            while True:
                today = pd.Timestamp.now().strftime("%Y-%m-%d")
                with _open_store(db) as store:
                    provider = AkShareProvider()
                    if today != last_day:
                        try:
                            ingest_ops.ingest_stocks(store, provider, archive=True)
                            console.print("[green]股票列表已更新[/green]")
                        except Exception as exc:  # 常驻进程:任何单步失败都不退出
                            console.print(f"[red]股票列表失败：{exc}(下一轮自动重试)[/red]")
                        try:
                            ingest_ops.ingest_calendar(store, provider)
                            console.print("[green]交易日历已更新[/green]")
                        except Exception as exc:
                            console.print(f"[red]交易日历失败：{exc}(下一轮自动重试)[/red]")
                        last_day = today
                    symbols = store.universe_asof(today)
                    if symbols:
                        try:
                            summary = collect_ops.collect_daily(
                                store,
                                provider,
                                symbols,
                                workers=workers,
                                interval=pause,
                                start=start,
                            )
                            console.print(
                                f"[green]日线增量：{len(summary['succeeded'])}/{summary['symbols']}"
                                f" 只成功,写入 {summary['rows']} 行[/green]"
                            )
                            if summary["failed"]:
                                console.print(
                                    f"[yellow]失败 {len(summary['failed'])} 只,"
                                    "下一轮自动补漏[/yellow]"
                                )
                            if summary.get("interrupted"):
                                raise KeyboardInterrupt
                        except Exception as exc:
                            console.print(f"[red]日线采集失败：{exc}(下一轮自动重试)[/red]")
                    else:
                        console.print("[yellow]库内暂无股票池,等待股票列表入库成功[/yellow]")
                    try:
                        snapshot = ingest_ops.ingest_snapshot(store, provider)
                        console.print(
                            f"[green]快照：{snapshot['date']} 共 {snapshot['total']} 只[/green]"
                        )
                    except Exception as exc:
                        console.print(f"[red]快照失败：{exc}(下一轮自动重试)[/red]")
                if once:
                    break
                console.print(f"[cyan]本轮完成,{interval} 秒后开始下一轮(Ctrl-C 退出)[/cyan]")
                time.sleep(interval)
    except KeyboardInterrupt:
        console.print("[yellow]采集器已退出,进度已保存,重启自动续传[/yellow]")
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc


@collect_app.command("start")
def collect_start(
    interval: int = typer.Option(1800, min=1, help="Seconds between collection cycles"),
    workers: int = typer.Option(4, min=1, max=16, help="Parallel fetch worker threads"),
    pause: float = typer.Option(0.3, min=0, help="Min seconds between requests (global)"),
    start: str = typer.Option(
        "19901219", help="History anchor for symbols without local data (YYYYMMDD)"
    ),
    dividends: bool = typer.Option(
        False, "--dividends", help="Run full-market dividend events ingestion instead"
    ),
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """以独立后台进程启动常驻采集(脱离终端),日志追加到 logs/collect.log。

    --dividends 改跑全市场分红送转事件入库,日志 logs/collect_dividends.log。
    """
    try:
        pid = collect_service.start(
            db, interval=interval, workers=workers, pause=pause, start=start, dividends=dividends
        )
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    log_name = "collect_dividends.log" if dividends else "collect.log"
    console.print(f"[green]后台采集器已启动：PID {pid},日志 logs/{log_name}[/green]")


@collect_app.command("stop")
def collect_stop(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
    force: bool = typer.Option(False, "--force", help="SIGTERM 超时仍未退出时强制 SIGKILL"),
) -> None:
    """停止后台采集器(SIGTERM 干净退出,当前进度保存,重启续传)。"""
    result = collect_service.stop(db, force=force)
    if result["stopped"]:
        suffix = "(强制结束)" if result.get("forced") else ""
        console.print(f"[green]采集器已停止(PID {result['pid']}){suffix},进度已保存[/green]")
    elif result["reason"] == "not_running":
        console.print("[yellow]采集器未在运行(无 PID 文件或已清理残留)[/yellow]")
    else:
        console.print(
            f"[yellow]PID {result['pid']} 尚未退出(可能有在途请求),稍后查看 logs/collect.log;"
            "可加 --force 强制结束[/yellow]"
        )


@collect_app.command("status")
def collect_status(
    db: Path = typer.Option(_DEFAULT_DB, "--db", help="SQLite database path"),
) -> None:
    """查看采集器进程 / 最近日志 / 最新日线任务进度。"""
    info = collect_service.status(db)
    if info["running"]:
        console.print(f"[green]采集器运行中：PID {info['pid']}[/green]")
    else:
        console.print("[yellow]采集器未在运行[/yellow]")
    if info["log_tail"]:
        console.print("[cyan]最近日志(logs/collect.log)：[/cyan]")
        for line in info["log_tail"]:
            console.print(line)
    job = info["daily_job"]
    if job:
        console.print(
            f"[cyan]最新日线任务 #{job['job_id']}：{job['status']},"
            f"成功 {job['success']}/{job['total']},失败 {job['failed']}[/cyan]"
        )


# ---------------------------------------------------------------- Web 服务 --
@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(8000, min=1, max=65535, help="Bind port"),
) -> None:
    """Run the FastAPI backend for the React workbench (needs the web extra)."""
    import importlib

    try:
        importlib.import_module("uvicorn")
        importlib.import_module("freedomquant.web.api")
    except ImportError as exc:
        console.print('[red]缺少 Web 依赖,请先安装：pip install -e ".[web]"[/red]')
        raise typer.Exit(code=1) from exc
    import sys

    import uvicorn

    console.print(f"[green]API 服务启动：http://{host}:{port}（文档 /docs）[/green]")
    # Ctrl+C 退不出的两个根因都在这兜住:
    # 1) 在途慢请求(大库查询/抓取)会让 uvicorn 优雅退出无限等待 -> 限 3 秒强断连接;
    # 2) uvicorn 返回后,卡住的 anyio 工作线程是非守护线程,解释器 finalize 仍会等它跑完 ->
    #    本地服务直接硬退出(库连接按请求 with 管理,WAL 由 SQLite 自行恢复)。
    try:
        uvicorn.run(
            "freedomquant.web.api:app", host=host, port=port, timeout_graceful_shutdown=3
        )
    except KeyboardInterrupt:
        pass
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


# 直接以脚本方式运行本文件时(如 python -m freedomquant.cli)调用 app;
# 通过 pip 安装的 quant 命令走入口点,不经过这一行
if __name__ == "__main__":
    app()
