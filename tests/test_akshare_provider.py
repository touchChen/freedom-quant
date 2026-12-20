"""AkShareProvider.financials 的单元测试.

不依赖网络:通过 sys.modules 注入假的 akshare 模块,
只验证归一化逻辑(抽列、连接、过滤、排序、回退)。
"""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from freedomquant.data.akshare_provider import AkShareProvider

REQUIRED_COLUMNS = {"revenue", "net_profit", "total_assets", "total_equity", "total_liabilities"}


def _fake_profit_sheet(symbol):
    # 东财原始形态:REPORT_DATE 带时间后缀,累计口径,日期降序
    return pd.DataFrame(
        {
            "REPORT_DATE": [
                "2024-12-31 00:00:00",
                "2024-06-30 00:00:00",
                "2023-12-31 00:00:00",
                "2023-06-30 00:00:00",
            ],
            "REPORT_TYPE": ["年报", "中报", "年报", "中报"],
            "OPERATE_INCOME": [1500.0, 800.0, 1400.0, 700.0],
            "PARENT_NETPROFIT": [700.0, 350.0, 650.0, 320.0],
            "NETPROFIT": [710.0, 355.0, 660.0, 325.0],  # 干扰列,不应被使用
        }
    )


def _fake_balance_sheet(symbol):
    return pd.DataFrame(
        {
            "REPORT_DATE": [
                "2024-12-31 00:00:00",
                "2024-06-30 00:00:00",
                "2023-12-31 00:00:00",
                "2023-06-30 00:00:00",
            ],
            "TOTAL_ASSETS": [3000.0, 2900.0, 2800.0, 2700.0],
            # 首期归母权益缺失,应回退到 TOTAL_EQUITY
            "TOTAL_PARENT_EQUITY": [pd.NA, 2100.0, 2200.0, 2000.0],
            "TOTAL_EQUITY": [2300.0, 2150.0, 2250.0, 2050.0],
            "TOTAL_LIABILITIES": [800.0, 750.0, 600.0, 650.0],
        }
    )


@pytest.fixture()
def provider(monkeypatch):
    """注入假 akshare 模块,绕过网络请求。"""
    fake_ak = SimpleNamespace(
        stock_profit_sheet_by_report_em=_fake_profit_sheet,
        stock_balance_sheet_by_report_em=_fake_balance_sheet,
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    return AkShareProvider()


def test_financials_normalized_columns(provider):
    result = provider.financials("600031")
    # 必须包含 fundamentals 要求的全部列,且 report_period 归一化为纯日期
    assert REQUIRED_COLUMNS.issubset(result.columns)
    assert set(result["report_period"]) == {"2024-12-31", "2024-06-30", "2023-12-31", "2023-06-30"}
    assert (result["symbol"] == "600031").all()
    # 利润取归母口径(PARENT_NETPROFIT),而非 NETPROFIT
    assert result.loc[0, "net_profit"] == pytest.approx(700.0)


def test_financials_sorted_desc_and_limit(provider):
    result = provider.financials("600031", limit=2)
    assert len(result) == 2
    # 降序:最新报告期在最前
    assert list(result["report_period"]) == ["2024-12-31", "2024-06-30"]


def test_financials_yearly_filter(provider):
    result = provider.financials("600031", yearly=True)
    assert set(result["report_type"]) == {"年报"}
    assert len(result) == 2


def test_financials_equity_fallback(provider):
    result = provider.financials("600031")
    # 2024-12-31 的归母权益缺失 -> 回退 TOTAL_EQUITY = 2300
    latest = result[result["report_period"] == "2024-12-31"].iloc[0]
    assert latest["total_equity"] == pytest.approx(2300.0)
    # 其他期使用归母权益
    prior = result[result["report_period"] == "2023-12-31"].iloc[0]
    assert prior["total_equity"] == pytest.approx(2200.0)


def test_financials_feeds_calculate_ratios(provider):
    """端到端:provider 输出可直接被 calculate_ratios 消费。"""
    from freedomquant.analysis.fundamentals import calculate_ratios

    result = provider.financials("600031", limit=1)
    ratios = calculate_ratios(result)
    assert ratios.loc[0, "net_margin"] == pytest.approx(700.0 / 1500.0)
    assert ratios.loc[0, "debt_to_assets"] == pytest.approx(800.0 / 3000.0)


def test_financials_rejects_bad_symbol(provider):
    with pytest.raises(ValueError):
        provider.financials("60051X")
    with pytest.raises(ValueError):
        provider.financials("6000311")


def test_financials_missing_source_column(monkeypatch):
    """akshare 未来改列名时,应抛带指引的 RuntimeError 而非 KeyError。"""

    def broken_profit(symbol):
        # 非空但缺 PARENT_NETPROFIT 列,触发 _extract 的列校验
        return pd.DataFrame({"REPORT_DATE": ["2024-12-31 00:00:00"], "OPERATE_INCOME": [1.0]})

    fake_ak = SimpleNamespace(
        stock_profit_sheet_by_report_em=broken_profit,
        stock_balance_sheet_by_report_em=_fake_balance_sheet,
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    with pytest.raises(RuntimeError, match="PARENT_NETPROFIT"):
        AkShareProvider().financials("600031")


# --------------------------------------------------------------------------- --
# 多数据源回退链
# --------------------------------------------------------------------------- --
def _fake_em_daily(**kwargs):
    """东财日线原始形态:中文列名。"""
    return pd.DataFrame(
        {
            "日期": ["2024-01-02", "2024-01-03"],
            "开盘": [13.79, 13.73],
            "收盘": [13.76, 13.63],
            "最高": [13.85, 13.77],
            "最低": [13.71, 13.53],
            "成交量": [360391.0, 388458.0],  # 手
            "成交额": [4971982000.0, 5293690000.0],
            "涨跌幅": [np.nan, -0.94],
            "换手率": [0.43, 0.46],
        }
    )


def _fake_tx_daily(**kwargs):
    """腾讯日线:英文列名,成交量为股、换手率为小数。"""
    return pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-03"],
            "open": [12.72, 12.66],
            "close": [12.69, 12.56],
            "high": [12.78, 12.66],
            "low": [12.64, 12.51],
            "volume": [36039100.0, 38845762.0],
            "turnover": [0.0043, 0.0046],
            "amount": [497198200.0, 529369000.0],
        }
    )


def _boom(message):
    def raiser(**kwargs):
        raise RuntimeError(message)

    return raiser


def _install(monkeypatch, **attrs):
    monkeypatch.setitem(__import__("sys").modules, "akshare", SimpleNamespace(**attrs))
    return AkShareProvider()


def test_daily_prefers_eastmoney(monkeypatch):
    tx_calls = []
    _install(
        monkeypatch,
        stock_zh_a_hist_em=lambda **kw: _fake_em_daily(),
        stock_zh_a_hist_tx=lambda **kw: tx_calls.append(kw) or _fake_tx_daily(),
    )
    result = AkShareProvider().daily_history("600031", "20240101", "20240131")
    assert tx_calls == []  # 首选源成功,不应触碰备用源
    assert list(result["close"]) == [13.76, 13.63]
    assert list(result.columns) == [
        "date",
        "open",
        "close",
        "high",
        "low",
        "volume",
        "amount",
        "change_pct",
        "turnover_rate",
    ]


def test_daily_falls_back_to_tencent(monkeypatch):
    """东财被限流时自动切腾讯,并把单位对齐东财口径(股->手、小数->百分数)。"""
    provider = _install(
        monkeypatch,
        stock_zh_a_hist_em=_boom("东方财富 push2 行情服务器断开了连接,被临时限流"),
        stock_zh_a_hist_tx=lambda **kw: _fake_tx_daily(),
    )
    result = provider.daily_history("600031", "20240101", "20240131")
    assert result["volume"].iloc[0] == pytest.approx(360391.0)  # 36039100 股 -> 手
    assert result["turnover_rate"].iloc[0] == pytest.approx(0.43)
    # change_pct 由收盘推导:首期无基数为 NaN
    assert pd.isna(result["change_pct"].iloc[0])
    assert result["change_pct"].iloc[1] == pytest.approx((12.56 / 12.69 - 1) * 100)


def test_daily_falls_back_to_sina(monkeypatch):
    provider = _install(
        monkeypatch,
        stock_zh_a_hist_em=_boom("限流"),
        stock_zh_a_hist_tx=_boom("腾讯接口异常"),
        stock_zh_a_hist_sina=lambda **kw: pd.DataFrame(
            {
                "date": ["2024-01-02", "2024-01-03"],
                "open": [13.79, 13.73],
                "high": [13.85, 13.77],
                "low": [13.71, 13.53],
                "close": [13.76, 13.63],
                "volume": [36039073.0, 38845762.0],
                "amount": [497198214.0, 529369041.0],
                "turnover": [0.004258, 0.004589],
            }
        ),
    )
    result = provider.daily_history("600031", "20240101", "20240131")
    assert list(result["close"]) == [13.76, 13.63]
    assert result["volume"].iloc[0] == pytest.approx(360390.73)


def test_daily_aggregates_all_errors(monkeypatch):
    """三源全失败:报错应能定位到每个源及原始异常。"""
    provider = _install(
        monkeypatch,
        stock_zh_a_hist_em=_boom("东财限流"),
        stock_zh_a_hist_tx=_boom("腾讯断连"),
        stock_zh_a_hist_sina=_boom("新浪断连"),
    )
    with pytest.raises(RuntimeError) as excinfo:
        provider.daily_history("600031", "20240101", "20240131")
    message = str(excinfo.value)
    assert "所有日线数据源均失败" in message
    for label in ("东方财富", "腾讯", "新浪"):
        assert label in message


def test_daily_history_adjust_passthrough(monkeypatch):
    """默认必须保持前复权(回测口径);显式 adjust="" 供股息率等场景取真实价。"""
    seen = []
    fake_ak = SimpleNamespace(
        stock_zh_a_hist_em=lambda **kw: seen.append(kw["adjust"]) or _fake_em_daily(),
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    provider = AkShareProvider()
    provider.daily_history("600031", "20240101", "20240131")
    provider.daily_history("600031", "20240101", "20240131", adjust="")
    assert seen == ["qfq", ""]


def test_daily_all_sources_empty_returns_empty_frame(monkeypatch):
    """源可用但都没数据(如未上市代码):返回空表,不报错——保持旧契约。"""
    provider = _install(
        monkeypatch,
        stock_zh_a_hist_em=lambda **kw: pd.DataFrame(),
        stock_zh_a_hist_tx=lambda **kw: pd.DataFrame(),
        stock_zh_a_hist_sina=lambda **kw: pd.DataFrame(),
    )
    result = provider.daily_history("999999", "20240101", "20240131")
    assert result.empty


def _fake_sina_report(symbol=None, indicator=None):
    """新浪报表原始形态:报告日为紧凑整数,收入为字符串(测试 to_numeric)。"""
    if indicator == "利润表":
        return pd.DataFrame(
            {
                "报告日": [20241231, 20231231],
                "营业总收入": ["1500", "1400"],
                "归属于母公司所有者的净利润": [700.0, 650.0],
                "净利润": [710.0, 660.0],  # 干扰列,不应被优先使用
            }
        )
    return pd.DataFrame(
        {
            "报告日": [20241231, 20231231],
            "资产总计": [3000.0, 2800.0],
            "负债合计": [800.0, 600.0],
            "归属于母公司股东权益合计": [2200.0, 2200.0],
            "所有者权益(或股东权益)合计": [2300.0, 2250.0],  # 干扰列
        }
    )


def test_financials_falls_back_to_sina(monkeypatch):
    provider = _install(
        monkeypatch,
        stock_profit_sheet_by_report_em=_boom("东财限流"),
        stock_balance_sheet_by_report_em=_boom("东财限流"),
        stock_financial_report_sina=_fake_sina_report,
    )
    result = provider.financials("600031")
    assert REQUIRED_COLUMNS.issubset(result.columns)
    assert list(result["report_period"]) == ["2024-12-31", "2023-12-31"]
    # 收入字符串已转数值;利润优先归母口径;权益优先归母口径
    assert result.loc[0, "revenue"] == pytest.approx(1500.0)
    assert result.loc[0, "net_profit"] == pytest.approx(700.0)
    assert result.loc[0, "total_equity"] == pytest.approx(2200.0)
    # report_type 由报告日月/日推导
    assert set(result["report_type"]) == {"年报"}


def test_financials_sina_feeds_calculate_ratios(monkeypatch):
    """端到端:新浪回退输出同样可直接被 calculate_ratios 消费。"""
    from freedomquant.analysis.fundamentals import calculate_ratios

    provider = _install(
        monkeypatch,
        stock_profit_sheet_by_report_em=_boom("东财限流"),
        stock_balance_sheet_by_report_em=_boom("东财限流"),
        stock_financial_report_sina=_fake_sina_report,
    )
    ratios = calculate_ratios(provider.financials("600031", limit=1))
    assert ratios.loc[0, "debt_to_assets"] == pytest.approx(800.0 / 3000.0)


def test_financials_limit_zero_keeps_all(monkeypatch):
    """limit<=0 表示全部报告期,不做 head 截断。"""
    provider = _install(
        monkeypatch,
        stock_profit_sheet_by_report_em=_boom("东财限流"),
        stock_balance_sheet_by_report_em=_boom("东财限流"),
        stock_financial_report_sina=_fake_sina_report,
    )
    assert len(provider.financials("600031", limit=0)) == 2
    assert len(provider.financials("600031", limit=1)) == 1


def test_financials_sina_equity_alias_fallback(monkeypatch):
    """利润表/资产负债表只有合计口径时,退而使用含少数股东的权益。"""

    def only_total_equity(symbol=None, indicator=None):
        frame = _fake_sina_report(symbol=symbol, indicator=indicator)
        if indicator == "资产负债表":
            frame = frame.drop(columns=["归属于母公司股东权益合计"])
        else:
            frame = frame.drop(columns=["归属于母公司所有者的净利润"])
        return frame

    provider = _install(
        monkeypatch,
        stock_profit_sheet_by_report_em=_boom("东财限流"),
        stock_balance_sheet_by_report_em=_boom("东财限流"),
        stock_financial_report_sina=only_total_equity,
    )
    result = provider.financials("600031")
    assert result.loc[0, "total_equity"] == pytest.approx(2300.0)
    assert result.loc[0, "net_profit"] == pytest.approx(710.0)  # 回退到"净利润"


def test_market_snapshot_wraps_low_level_error(monkeypatch):
    """底层非 RuntimeError 异常(限流断连等)必须包装成 RuntimeError,供 CLI 统一捕获."""

    def bad(**kwargs):
        raise ConnectionError("东财 push2 服务器断开了连接")

    provider = _install(monkeypatch, stock_zh_a_spot_em=bad)
    with pytest.raises(RuntimeError, match="东财现货快照"):
        provider.market_snapshot()


def test_trading_calendar_normalized(monkeypatch):
    fake_ak = SimpleNamespace(
        tool_trade_date_hist_sina=lambda: pd.DataFrame(
            {"trade_date": ["2026-12-11", "2026-12-10", "2026-12-10", None]}
        )
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    result = AkShareProvider().trading_calendar()
    # 去重 + 升序 + YYYY-MM-DD;无效日期剔除;is_trading_day 恒为 1
    assert list(result["date"]) == ["2026-12-10", "2026-12-11"]
    assert (result["is_trading_day"] == 1).all()


def test_trading_calendar_empty_raises(monkeypatch):
    fake_ak = SimpleNamespace(tool_trade_date_hist_sina=lambda: pd.DataFrame())
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    with pytest.raises(RuntimeError, match="交易日历返回为空"):
        AkShareProvider().trading_calendar()


def test_trading_calendar_new_api_name(monkeypatch):
    # 新版 akshare 更名后的接口优先;旧名不存在也能工作
    fake_ak = SimpleNamespace(
        calendar_trade_date_hist_sina=lambda: pd.DataFrame({"trade_date": ["2026-12-11"]})
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    result = AkShareProvider().trading_calendar()
    assert list(result["date"]) == ["2026-12-11"]


def test_earnings_cross_section_undisclosed_period(monkeypatch):
    # 未披露报告期:东财返回 result=None,akshare 抛 TypeError → 归一化为空表
    def fetch(date):
        raise TypeError("'NoneType' object is not subscriptable")

    fake_ak = SimpleNamespace(stock_yjbb_em=fetch)
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    result = AkShareProvider().earnings_cross_section("20261231")
    assert result.empty


# ---- push2 限流熔断:冷却期内跳过东财,直走回退源 ----


@pytest.fixture(autouse=True)
def reset_em_cooldown(monkeypatch):
    """每个用例前后隔离 push2 冷却状态,避免跨用例污染。"""
    import freedomquant.data.akshare_provider as module

    monkeypatch.setattr(module, "_em_cooldown_until", 0.0)
    return module


def test_daily_skips_em_during_cooldown(monkeypatch, reset_em_cooldown):
    import time as time_module

    reset_em_cooldown._em_cooldown_until = time_module.time() + 600

    def em_must_not_be_called(**kwargs):
        raise AssertionError("冷却期内不应触碰东财 push2")

    fake_ak = SimpleNamespace(
        stock_zh_a_hist_em=em_must_not_be_called,
        stock_zh_a_hist_tx=lambda **kwargs: pd.DataFrame(
            {
                "date": ["2026-12-10"],
                "open": [10.0],
                "close": [10.0],
                "high": [10.0],
                "low": [10.0],
                "volume": [100000.0],
                "amount": [1e6],
                "turnover": [0.01],
            }
        ),
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    result = AkShareProvider().daily_history("600031", "20261201", "20261211", adjust="")
    assert len(result) == 1


def test_daily_rate_limit_opens_cooldown(monkeypatch, reset_em_cooldown):
    def em_limited(**kwargs):
        raise RuntimeError("东方财富 push2 行情服务器断开了连接,当前 IP 被临时限流")

    fake_ak = SimpleNamespace(
        stock_zh_a_hist_em=em_limited,
        stock_zh_a_hist_tx=lambda **kwargs: pd.DataFrame(
            {
                "date": ["2026-12-10"],
                "open": [10.0],
                "close": [10.0],
                "high": [10.0],
                "low": [10.0],
                "volume": [100000.0],
                "amount": [1e6],
                "turnover": [0.01],
            }
        ),
    )
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    result = AkShareProvider().daily_history("600031", "20261201", "20261211", adjust="")
    assert len(result) == 1
    assert reset_em_cooldown._em_blocked()  # 限流异常已开启冷却


def test_snapshot_fails_fast_during_cooldown(monkeypatch, reset_em_cooldown):
    import time as time_module

    reset_em_cooldown._em_cooldown_until = time_module.time() + 600

    def spot_must_not_be_called():
        raise AssertionError("冷却期内不应触碰东财 push2")

    fake_ak = SimpleNamespace(stock_zh_a_spot_em=spot_must_not_be_called)
    monkeypatch.setitem(__import__("sys").modules, "akshare", fake_ak)
    with pytest.raises(RuntimeError, match="冷却中"):
        AkShareProvider().market_snapshot()


def test_daily_sources_subset(monkeypatch):
    """sources 指定子集/顺序:只走腾讯,不触碰东财。"""
    em_calls = []
    provider = _install(
        monkeypatch,
        stock_zh_a_hist_em=lambda **kw: em_calls.append(kw) or _fake_em_daily(),
        stock_zh_a_hist_tx=lambda **kw: _fake_tx_daily(),
    )
    result = provider.daily_history("600031", "20240101", "20240131", sources=("tx",))
    assert em_calls == []
    assert list(result["close"]) == [12.69, 12.56]


def test_daily_sources_validation(monkeypatch):
    provider = _install(monkeypatch, stock_zh_a_hist_tx=lambda **kw: _fake_tx_daily())
    with pytest.raises(ValueError):
        provider.daily_history("600031", "20240101", "20240131", sources=())
    with pytest.raises(ValueError):
        provider.daily_history("600031", "20240101", "20240131", sources=("bad",))
