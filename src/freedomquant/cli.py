from pathlib import Path

import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from freedomquant.analysis.fundamentals import calculate_ratios
from freedomquant.backtest.moving_average import run_moving_average_backtest
from freedomquant.data.akshare_provider import AkShareProvider

app = typer.Typer(help="FreedomQuant — A-share investment research toolkit")
console = Console()


@app.command()
def history(
    symbol: str = typer.Argument(..., help="A-share symbol, e.g. 600519"),
    start: str = typer.Option(..., help="Start date: YYYYMMDD"),
    end: str = typer.Option(..., help="End date: YYYYMMDD"),
    output: Path | None = typer.Option(None, help="Optional CSV output path"),
) -> None:
    """Fetch daily historical prices from AkShare."""
    try:
        frame = AkShareProvider().daily_history(symbol, start, end)
    except (ImportError, RuntimeError, ValueError) as exc:
        console.print(f"[red]数据获取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        frame.to_csv(output, index=False, encoding="utf-8-sig")
        console.print(f"[green]已保存：{output}[/green]")
    else:
        console.print(frame.tail(10).to_string(index=False))


@app.command()
def fundamentals(csv_file: Path = typer.Argument(..., exists=True, readable=True)) -> None:
    """Calculate basic financial ratios from a normalized financial CSV."""
    result = calculate_ratios(pd.read_csv(csv_file))
    table = Table(title="基础财务指标")
    for column in result.columns:
        table.add_column(str(column))
    for row in result.astype(object).where(pd.notna(result), "-").itertuples(index=False, name=None):
        table.add_row(*(str(value) for value in row))
    console.print(table)


@app.command()
def backtest(
    csv_file: Path = typer.Argument(..., exists=True, readable=True),
    fast: int = typer.Option(20, min=1),
    slow: int = typer.Option(60, min=2),
) -> None:
    """Run a basic moving-average example on a CSV with date and close columns."""
    if fast >= slow:
        raise typer.BadParameter("fast must be smaller than slow")
    result = run_moving_average_backtest(pd.read_csv(csv_file), fast_window=fast, slow_window=slow)
    console.print(result.tail(10).to_string(index=False))
    if not result.empty:
        console.print(f"策略累计收益（未计交易成本）：{result['strategy_equity'].iloc[-1] - 1:.2%}")


if __name__ == "__main__":
    app()
