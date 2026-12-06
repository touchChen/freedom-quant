"""FreedomQuant 命令行入口(quant 命令的实现).

本文件基于 Typer 框架构建五个子命令:

- ``quant history``      从 AkShare 拉取 A 股日线行情
- ``quant financials``   从 AkShare 拉取财务报表,生成 fundamentals 所需的 CSV
- ``quant fundamentals`` 计算财务比率:读 CSV,或用 --symbol 在线取数(免中间文件)
- ``quant screen``       按财务阈值筛选:ROE / 资产负债率 / 营收增速
- ``quant backtest``     双均线回测:读价格 CSV,或用 --symbol/--start/--end 在线取价

调用示例::

    # 行情:拉取日线并预览 / 存盘
    quant history 600519 --start 20260101 --end 20261231
    quant history 600519 --start 20260101 --end 20261231 --output prices_600519.csv

    # 财务报表:生成 fundamentals 所需的 CSV(默认最近8期,可 --yearly 只要年报)
    quant financials 600031
    quant financials 600031 --yearly --limit 5 --output data/fin_600031.csv

    # 财务比率:离线读 CSV,或 --symbol 在线取数一步到位
    quant fundamentals financials_600031.csv
    quant fundamentals --symbol 600031 --yearly

    # 财务筛选:阈值用小数(0.15 即 15%),至少给一个过滤条件
    quant screen financials_600031.csv --min-roe 0.1 --max-debt-to-assets 0.7
    quant screen --symbol 600031 --yearly --min-revenue-growth 0.1

    # 双均线回测:离线读价格 CSV,或 --symbol 直接在线取价
    quant backtest prices_600519.csv
    quant backtest --symbol 600031 --start 20260101 --end 20261231 --fast 20 --slow 60

    # 任意子命令的完整参数说明
    quant <子命令> --help

原理速览:Typer 通过读取函数签名的"类型注解 + 默认值"自动生成
命令行参数解析。函数参数默认值里的 ``typer.Argument(...)`` /
``typer.Option(...)`` 并不是真正的缺省值,而是参数元数据
(帮助文本、校验规则等),运行时会被用户传入的命令行参数替换。

pyproject.toml 中的入口点: ``quant = "freedomquant.cli:app"``
表示执行 ``quant`` 命令时实际调用本模块的 ``app`` 对象。
"""

from pathlib import Path  # 跨平台文件路径对象,自带 parent/mkdir 等便捷方法

import pandas as pd  # 表格数据处理,所有子命令的返回值都是 DataFrame
import typer  # 命令行框架:函数 -> 子命令,参数注解 -> 命令行选项
from rich.console import Console  # 终端彩色输出
from rich.table import Table  # 终端表格渲染

# 项目内部功能模块:CLI 只做"参数解析 + 结果展示",业务逻辑都在这些模块里
from freedomquant.analysis.fundamentals import add_revenue_growth, calculate_ratios
from freedomquant.analysis.screening import screen_stocks
from freedomquant.backtest.moving_average import run_moving_average_backtest
from freedomquant.data.akshare_provider import AkShareProvider

# Typer 应用对象:所有子命令通过 @app.command() 装饰器注册到它上面
app = typer.Typer(help="FreedomQuant — A-share investment research toolkit")

# 全局共享一个 Console 实例(创建成本高,且统一输出样式)
console = Console()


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
) -> pd.DataFrame:
    """fundamentals / screen 共用的双数据源加载:CSV 或 --symbol 在线取数。"""
    # 数据源校验写成显式三分支(而非一行异或表达式),
    # 让 Pylance 能在 elif 分支把 csv_file 收窄为 Path
    if symbol is not None:
        if csv_file is not None:
            raise typer.BadParameter("CSV path and --symbol are mutually exclusive")
        # 等价于 "quant financials SYMBOL" + 读文件 两步的内存版,列格式完全一致
        try:
            frame = AkShareProvider().financials(symbol, yearly=yearly, limit=limit)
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


# ---------------------------------------------------------------- 行情获取 --
@app.command()
def history(
    # ... 表示必填参数;help 会出现在 `quant history --help` 中
    symbol: str = typer.Argument(..., help="A-share symbol, e.g. 600031"),
    start: str = typer.Option(..., help="Start date: YYYYMMDD"),
    end: str = typer.Option(..., help="End date: YYYYMMDD"),
    # Path | None 类型 + 默认 None:不传 --output 时值为 None
    output: Path | None = typer.Option(None, help="Optional CSV output path"),
) -> None:
    """Fetch daily historical prices from AkShare."""
    try:
        # 调用数据源封装层拉取日线;网络失败/依赖缺失会在 Provider 内抛异常
        frame = AkShareProvider().daily_history(symbol, start, end)
    except (ImportError, RuntimeError, ValueError) as exc:
        # 只捕获预期异常,打印友好中文提示;
        # raise ... from exc 保留原始异常链,便于调试
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc  # 以退出码 1 结束,shell 可感知失败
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
) -> None:
    """Fetch financial statements from AkShare and save the CSV for `quant fundamentals`."""
    try:
        frame = AkShareProvider().financials(symbol, yearly=yearly, limit=limit)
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
) -> None:
    """Calculate basic financial ratios from a CSV or live AkShare data (--symbol)."""
    frame = _load_financials(csv_file, symbol, yearly=yearly, limit=limit)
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
) -> None:
    """Filter reporting periods by fundamental thresholds from a CSV or live AkShare data."""
    # 没有任何阈值时筛选无意义(等于全量输出),提前拒绝
    if min_roe is None and max_debt_to_assets is None and min_revenue_growth is None:
        raise typer.BadParameter(
            "provide at least one filter: --min-roe / --max-debt-to-assets / --min-revenue-growth"
        )
    frame = _load_financials(csv_file, symbol, yearly=yearly, limit=limit)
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
        # 等价于 "quant history SYMBOL --start .. --end .." 的内存版,数据不落盘
        try:
            prices = AkShareProvider().daily_history(symbol, start, end)
        except (ImportError, RuntimeError, ValueError) as exc:
            console.print(f"[red]数据获取失败：{exc}[/red]")
            raise typer.Exit(code=1) from exc
    elif csv_file is not None:
        prices = pd.read_csv(csv_file)
    else:
        raise typer.BadParameter("provide either a CSV path or --symbol")
    # 核心回测逻辑在 backtest 模块中,这里只传参数并展示结果
    result = run_moving_average_backtest(prices, fast_window=fast, slow_window=slow)
    # 预览最近 10 行明细(含每日净值等列)
    console.print(result.tail(10).to_string(index=False))
    if not result.empty:
        # strategy_equity 是累计净值序列(初始为 1.0):
        # 末值 - 1 即策略累计收益率,:.2% 格式化为百分数
        console.print(f"策略累计收益（未计交易成本）：{result['strategy_equity'].iloc[-1] - 1:.2%}")


# 直接以脚本方式运行本文件时(如 python -m freedomquant.cli)调用 app;
# 通过 pip 安装的 quant 命令走入口点,不经过这一行
if __name__ == "__main__":
    app()
