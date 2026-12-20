"""AkShare 数据源适配层,内置多平台回退链以规避单点限流.

东方财富(push2 行情接口)对同一 IP 的短周期请求限流很严:被限流后
5~40 分钟不可用,而腾讯、新浪的同类接口限制宽松得多。因此:

- 日线行情:东方财富 -> 腾讯 -> 新浪,逐个尝试,返回前统一归一化列名与单位
  (成交量统一为"手",换手率/涨跌幅统一为百分数口径)。
- 财务报表:东方财富(三表接口)-> 新浪(利润表/资产负债表),
  两源都归一化为 `calculate_ratios` 所需的 5 个数值列后再做公共后处理。
- 估值历史:东方财富 stock_value_em -> 百度分指标序列,归一化为 date/pe_ttm/pb;
  dv_ttm(股息率 TTM)由分红明细(东财 -> 新浪)× 不复权收盘价在线推导,尽力而为。

任一源失败(限流、断连、接口改名、返回空)都记录错误并切换下一源;
全部失败时把各源错误聚合抛出,便于定位是网络问题还是接口变更。
"""

from __future__ import annotations

import time

import pandas as pd

# 东财 push2 家族(现货/历史行情共用)限流熔断:命中限流后冷却期内跳过东财,
# 直走腾讯/新浪,避免全市场批量任务逐股撞墙、反复触发延长封禁。
_EM_COOLDOWN_SECONDS = 40 * 60
_em_cooldown_until = 0.0


def _em_blocked() -> bool:
    return time.time() < _em_cooldown_until


def _note_em_error(exc: Exception) -> None:
    """识别 push2 限流类异常并开启冷却(其余异常不影响东财可用性)。"""
    global _em_cooldown_until
    text = f"{type(exc).__name__}: {exc}"
    if "Push2RateLimitError" in text or "限流" in text:
        _em_cooldown_until = time.time() + _EM_COOLDOWN_SECONDS


# 日线归一化后的规范列(各源实际返回哪些保留哪些,顺序固定)
_DAILY_COLUMNS = [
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

# 报表归一化后的规范列(calculate_ratios 的 5 个必需列 + 标识列)
_FINANCIAL_COLUMNS = [
    "symbol",
    "report_period",
    "report_type",
    "revenue",
    "net_profit",
    "total_assets",
    "total_equity",
    "total_liabilities",
]

# 估值历史归一化后的规范列(dv_ttm 由分红明细+不复权价推导,失败时省略)
_VALUATION_COLUMNS = ["date", "pe_ttm", "pb", "dv_ttm"]

# 业绩报表横截面归一化列(比率统一小数口径)
_EARNINGS_COLUMNS = [
    "symbol",
    "name",
    "industry",
    "eps",
    "revenue",
    "revenue_yoy",
    "revenue_qoq",
    "net_profit",
    "net_profit_yoy",
    "net_profit_qoq",
    "bps",
    "roe",
    "cashflow_ps",
    "gross_margin",
    "announcement_date",
]

# 实时快照归一化列(涨跌幅/换手率百分数口径,与日线一致)
_SNAPSHOT_COLUMNS = [
    "symbol",
    "name",
    "close",
    "change_pct",
    "volume",
    "amount",
    "turnover_rate",
    "pe_dynamic",
    "pb",
    "total_mv",
    "float_mv",
]


def _em_symbol(symbol: str) -> str:
    """Map a bare 6-digit A-share code to EastMoney's prefixed form (SH/SZ/BJ).

    东财报表接口要求带市场前缀:6/9 开头为沪市,4/8 开头为北交所,其余为深市。
    """
    if symbol.startswith(("6", "9")):
        return f"SH{symbol}"
    if symbol.startswith(("4", "8")):
        return f"BJ{symbol}"
    return f"SZ{symbol}"


def _plain_symbol(symbol: str) -> str:
    """6 位代码 -> 小写市场前缀形式(sh/sz/bj),新浪与腾讯接口共用该格式。"""
    if symbol.startswith(("6", "9")):
        return f"sh{symbol}"
    if symbol.startswith(("4", "8")):
        return f"bj{symbol}"
    return f"sz{symbol}"


class AkShareProvider:
    """Market-data adapter backed by AkShare, with per-source fallback."""

    # ---- 内部工具:各方法共用 ----

    @staticmethod
    def _require_akshare():
        """延迟导入 akshare,未安装时给出明确的安装指引。"""
        try:
            import akshare as ak
        except ImportError as exc:
            raise ImportError('Install the data extra: pip install -e ".[data]"') from exc
        return ak

    @staticmethod
    def _validate_symbol(symbol: str) -> None:
        if not symbol.isdigit() or len(symbol) != 6:
            raise ValueError("A-share symbol must contain exactly 6 digits")

    @staticmethod
    def _extract(frame: pd.DataFrame, mapping: dict[str, str], api_name: str) -> pd.DataFrame:
        """按 mapping(源列 -> 目标列)取列并改名;源列缺失时报可读的错误。"""
        missing = [source for source in mapping if source not in frame.columns]
        if missing:
            raise RuntimeError(
                f"AkShare {api_name} 返回列有变化,缺少: {', '.join(missing)};"
                "请用 ak.interface_info() 查看最新字段"
            )
        return frame[list(mapping)].rename(columns=mapping)

    @staticmethod
    def _attr(ak, name: str, label: str):
        """取 akshare 模块函数;不存在(旧版本)时抛出带版本提示的异常,交给回退链记录。"""
        fetch = getattr(ak, name, None)
        if fetch is None:
            raise RuntimeError(
                f"当前 akshare 版本缺少 {label}({name}),请升级: pip install -U akshare"
            )
        return fetch

    @staticmethod
    def _pct_change(series: pd.Series) -> pd.Series:
        """环比变化率(小数);首期无基数为 NaN。用 shift 实现,避开 pct_change 的口径歧义。"""
        return series / series.shift(1) - 1

    # ---- 日线行情:东财 -> 腾讯 -> 新浪 ----

    def daily_history(
        self,
        symbol: str,
        start: str,
        end: str,
        *,
        adjust: str = "qfq",
        sources: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        """拉取日线,任一数据源失败自动切换下一个;默认前复权。

        :param adjust: "qfq" 前复权 / "hfq" 后复权 / "" 不复权。
            不复权口径供股息率等"真实历史价格"场景使用。
        :param sources: 数据源顺序/子集,如 ("tx", "sina", "em");
            None 为默认 em→tx→sina。采集器用它做源轮询分摊请求压力。
        注意:各源的复权基准日可能略有差异,跨源拼接的序列不保证绝对可比;
        同一次调用内始终来自同一数据源,单序列内部一致。
        """
        ak = self._require_akshare()
        self._validate_symbol(symbol)
        if len(start) != 8 or len(end) != 8:
            raise ValueError("Dates must use YYYYMMDD format")
        order = tuple(sources) if sources is not None else ("em", "tx", "sina")
        if not order or set(order) - {"em", "tx", "sina"}:
            raise ValueError("sources 只能包含 em / tx / sina 且非空")
        return self._daily(ak, symbol, start, end, adjust, order)

    def _daily(
        self,
        ak,
        symbol: str,
        start: str,
        end: str,
        adjust: str,
        sources: tuple[str, ...] = ("em", "tx", "sina"),
    ) -> pd.DataFrame:
        """日线回退链主体(公开入口 daily_history 已完成参数校验)。"""
        errors: list[str] = []
        saw_empty = False
        fetchers = {
            "em": ("东方财富", lambda: self._daily_em(ak, symbol, start, end, adjust)),
            "tx": ("腾讯", lambda: self._daily_tx(ak, symbol, start, end, adjust)),
            "sina": ("新浪", lambda: self._daily_sina(ak, symbol, start, end, adjust)),
        }
        for key in sources:
            name, fetch = fetchers[key]
            if name == "东方财富" and _em_blocked():
                continue  # 限流冷却中:不再触碰 push2,直走回退源
            try:
                frame = fetch()
            except Exception as exc:  # 限流/断连/接口变更等,记录后换源
                if name == "东方财富":
                    _note_em_error(exc)
                errors.append(f"[{name}] {exc}")
                continue
            if frame is not None and not frame.empty:
                return frame
            saw_empty = True  # 源可用但该区间无数据(如新股/退市),继续试下一源

        if errors:
            raise RuntimeError("所有日线数据源均失败：\n" + "\n".join(errors)) from None
        # 各源都正常响应但都没有数据:保持旧契约,返回空表
        if saw_empty:
            return pd.DataFrame(columns=_DAILY_COLUMNS)
        raise RuntimeError("没有可用的日线数据源,请升级 akshare: pip install -U akshare")

    def _finalize_daily(self, frame: pd.DataFrame) -> pd.DataFrame:
        """按规范列序取存在的列。"""
        return frame[[column for column in _DAILY_COLUMNS if column in frame.columns]].copy()

    def _daily_em(self, ak, symbol: str, start: str, end: str, adjust: str) -> pd.DataFrame | None:
        # AkShare 1.20.46 将 stock_zh_a_hist 更名为 stock_zh_a_hist_em(数据源为东方财富)。
        # 新名不存在时回退旧名,兼容旧版 akshare;两者签名一致。
        fetch = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
        if fetch is None:
            raise RuntimeError("当前 akshare 版本缺少 A 股日线接口")
        frame = fetch(symbol=symbol, period="daily", start_date=start, end_date=end, adjust=adjust)
        if frame is None or frame.empty:
            return None
        rename = {
            "日期": "date",
            "开盘": "open",
            "收盘": "close",
            "最高": "high",
            "最低": "low",
            "成交量": "volume",
            "成交额": "amount",
            "涨跌幅": "change_pct",
            "换手率": "turnover_rate",
        }
        return self._finalize_daily(frame.rename(columns=rename))

    def _daily_tx(self, ak, symbol: str, start: str, end: str, adjust: str) -> pd.DataFrame | None:
        """腾讯日线:列名已是英文,但成交量单位是股、换手率是小数,需对齐东财口径。"""
        fetch = self._attr(ak, "stock_zh_a_hist_tx", "腾讯日线接口")
        frame = fetch(symbol=_plain_symbol(symbol), start_date=start, end_date=end, adjust=adjust)
        if frame is None or frame.empty:
            return None
        frame = frame.rename(columns={"turnover": "turnover_rate"})
        frame["volume"] = frame["volume"] / 100  # 股 -> 手,与东财一致
        frame["turnover_rate"] = frame["turnover_rate"] * 100  # 小数 -> 百分数
        frame["change_pct"] = self._pct_change(frame["close"]) * 100
        return self._finalize_daily(frame)

    def _daily_sina(
        self, ak, symbol: str, start: str, end: str, adjust: str
    ) -> pd.DataFrame | None:
        """新浪日线(stock_zh_a_hist_sina,旧版 akshare 里叫 stock_zh_a_daily)。"""
        fetch = getattr(ak, "stock_zh_a_hist_sina", None) or getattr(ak, "stock_zh_a_daily", None)
        if fetch is None:
            raise RuntimeError("当前 akshare 版本缺少新浪日线接口")
        frame = fetch(symbol=_plain_symbol(symbol), start_date=start, end_date=end, adjust=adjust)
        if frame is None or frame.empty:
            return None
        if "turnover" in frame.columns:  # 新浪换手率 = 成交量/流通股本(小数)
            frame = frame.rename(columns={"turnover": "turnover_rate"})
            frame["turnover_rate"] = frame["turnover_rate"] * 100
        frame["volume"] = frame["volume"] / 100  # 股 -> 手
        frame["change_pct"] = self._pct_change(frame["close"]) * 100
        return self._finalize_daily(frame)

    # ---- 财务报表:东财 -> 新浪 ----

    def financials(self, symbol: str, *, yearly: bool = False, limit: int = 8) -> pd.DataFrame:
        """拉取单只 A 股财务报表,归一化为 `calculate_ratios` 所需格式,东财失败自动回退新浪。

        数据源与口径:
        - 东方财富 stock_profit_sheet_by_report_em / stock_balance_sheet_by_report_em,
          累计口径三表;权益优先取归母(TOTAL_PARENT_EQUITY,缺失回退 TOTAL_EQUITY)。
        - 新浪 stock_financial_report_sina(利润表/资产负债表),
          同为累计口径;report_type 由报告日(月/日)推导。

        返回列:symbol, report_period(YYYY-MM-DD), report_type(年报/中报/...),
        revenue, net_profit, total_assets, total_equity, total_liabilities。

        :param symbol: 6 位 A 股代码,如 "600031"
        :param yearly: True 时只保留年报,便于跨年比较
        :param limit: 最多保留最近几个报告期(按报告期降序);<=0 表示全部
        """
        ak = self._require_akshare()
        self._validate_symbol(symbol)

        errors: list[str] = []
        merged: pd.DataFrame | None = None
        for name, fetch in (
            ("东方财富", lambda: self._financials_em(ak, symbol)),
            ("新浪", lambda: self._financials_sina(ak, symbol)),
        ):
            try:
                merged = fetch()
            except Exception as exc:
                errors.append(f"[{name}] {exc}")
                merged = None
                continue
            if merged is not None and not merged.empty:
                break
            errors.append(f"[{name}] 返回空数据")
            merged = None

        if merged is None:
            if errors:
                raise RuntimeError("所有财务报表数据源均失败：\n" + "\n".join(errors)) from None
            return pd.DataFrame(columns=_FINANCIAL_COLUMNS)

        # ---- 两个数据源共用的后处理 ----
        if yearly:
            merged = merged[merged["report_type"] == "年报"]
        # 各源均按报告期降序返回;显式排序保证 limit 取到"最近"的 N 期
        merged = merged.sort_values("report_period", ascending=False)
        if limit > 0:
            merged = merged.head(limit)
        merged.insert(0, "symbol", symbol)
        return merged[_FINANCIAL_COLUMNS].reset_index(drop=True)

    def _financials_em(self, ak, symbol: str) -> pd.DataFrame:
        profit = self._attr(ak, "stock_profit_sheet_by_report_em", "东财利润表接口")(
            symbol=_em_symbol(symbol)
        )
        balance = self._attr(ak, "stock_balance_sheet_by_report_em", "东财资产负债表接口")(
            symbol=_em_symbol(symbol)
        )
        if profit.empty or balance.empty:
            return pd.DataFrame()

        income = self._extract(
            profit,
            {
                "REPORT_DATE": "report_period",
                "REPORT_TYPE": "report_type",
                "OPERATE_INCOME": "revenue",
                "PARENT_NETPROFIT": "net_profit",
            },
            api_name="stock_profit_sheet_by_report_em",
        )
        assets = self._extract(
            balance,
            {
                "REPORT_DATE": "report_period",
                "TOTAL_ASSETS": "total_assets",
                "TOTAL_PARENT_EQUITY": "total_equity",
                "TOTAL_LIABILITIES": "total_liabilities",
            },
            api_name="stock_balance_sheet_by_report_em",
        )
        # 少数公司归母权益缺失时回退到含少数股东权益的 TOTAL_EQUITY
        if "TOTAL_EQUITY" in balance.columns:
            assets["total_equity"] = assets["total_equity"].fillna(balance["TOTAL_EQUITY"])

        # ---- 报告期归一化为 YYYY-MM-DD 字符串,作为两表连接键 ----
        for frame in (income, assets):
            frame["report_period"] = pd.to_datetime(
                frame["report_period"], errors="coerce"
            ).dt.strftime("%Y-%m-%d")
        income = income.dropna(subset=["report_period"])
        assets = assets.dropna(subset=["report_period"])
        return income.merge(assets, on="report_period", how="inner")

    # 新浪报表里可能出现的列名别名 -> 规范列(按优先级排列,取第一个存在的)
    _SINA_PROFIT_ALIASES: dict[str, tuple[str, ...]] = {
        "revenue": ("营业总收入", "营业收入"),
        "net_profit": ("归属于母公司所有者的净利润", "净利润"),
    }
    _SINA_BALANCE_ALIASES: dict[str, tuple[str, ...]] = {
        "total_assets": ("资产总计", "总资产"),
        "total_liabilities": ("负债合计",),
        # 优先归母权益,与新浪归母净利润口径一致
        "total_equity": (
            "归属于母公司股东权益合计",
            "归属于母公司所有者权益合计",
            "所有者权益(或股东权益)合计",
            "所有者权益",
        ),
    }

    def _financials_sina(self, ak, symbol: str) -> pd.DataFrame:
        fetch = self._attr(ak, "stock_financial_report_sina", "新浪财务报表接口")
        code = _plain_symbol(symbol)
        profit = fetch(symbol=code, indicator="利润表")
        balance = fetch(symbol=code, indicator="资产负债表")
        if profit is None or profit.empty or balance is None or balance.empty:
            return pd.DataFrame()

        # 别名逐个探测:akshare 各版本间新浪列名偶有调整(如"所有者权益(或股东权益)合计")
        income = self._pick_columns(
            profit, {"report_period": ("报告日",), **self._SINA_PROFIT_ALIASES}, "新浪利润表"
        )
        assets = self._pick_columns(
            balance,
            {"report_period": ("报告日",), **self._SINA_BALANCE_ALIASES},
            "新浪资产负债表",
        )
        # 归母权益列存在但整列缺失值时,回退到含少数股东权益的口径
        equity_candidates = [
            column
            for aliases in (self._SINA_BALANCE_ALIASES["total_equity"],)
            for column in aliases
            if column in balance.columns
        ]
        if assets["total_equity"].isna().all() and len(equity_candidates) > 1:
            for fallback in equity_candidates[1:]:
                values = pd.to_numeric(balance[fallback], errors="coerce")
                if not values.isna().all():
                    assets["total_equity"] = values
                    break

        # 报告日为 20260930 之类的紧凑格式;归一化 + 同报告期去重(保留最新披露)
        def normalize_periods(frame: pd.DataFrame) -> pd.DataFrame:
            frame = frame.copy()
            frame["report_period"] = pd.to_datetime(
                frame["report_period"].astype(str), format="%Y%m%d", errors="coerce"
            ).dt.strftime("%Y-%m-%d")
            frame = frame.dropna(subset=["report_period"])
            return frame.drop_duplicates(subset=["report_period"], keep="first")

        income = normalize_periods(income)
        assets = normalize_periods(assets)

        merged = income.merge(assets, on="report_period", how="inner")
        if merged.empty:
            return merged
        # 数值列可能混有字符串,统一 to_numeric;失败列保留 NaN 由下游校验
        value_columns = (
            "revenue",
            "net_profit",
            "total_assets",
            "total_equity",
            "total_liabilities",
        )
        for column in value_columns:
            merged[column] = pd.to_numeric(merged[column], errors="coerce")
        merged["report_type"] = (
            merged["report_period"]
            .str[5:]
            .map({"12-31": "年报", "06-30": "中报", "03-31": "一季报", "09-30": "三季报"})
        )
        return merged

    def _pick_columns(
        self, frame: pd.DataFrame, spec: dict[str, tuple[str, ...]], api_name: str
    ) -> pd.DataFrame:
        """每个目标列按别名优先级取第一个存在的源列;全部缺失时报可读错误。"""
        mapping: dict[str, str] = {}
        for target, aliases in spec.items():
            for source in aliases:
                if source in frame.columns:
                    mapping[source] = target
                    break
            else:
                raise RuntimeError(
                    f"AkShare {api_name} 缺少可用列 {list(aliases)},"
                    "请用 ak.interface_info() 查看最新字段"
                )
        return frame[list(mapping)].rename(columns=mapping).copy()

    # ---- 股票列表与估值指标 ----

    def stock_list(self) -> pd.DataFrame:
        """全市场 A 股代码与名称:交易所官方列表优先,失败回退东财现货快照。

        返回列:symbol(6 位代码), name;按代码升序。
        """
        ak = self._require_akshare()
        errors: list[str] = []
        for name, fetch in (
            ("官方列表", lambda: self._stock_list_official(ak)),
            ("东方财富", lambda: self._stock_list_em(ak)),
        ):
            try:
                frame = fetch()
            except Exception as exc:
                errors.append(f"[{name}] {exc}")
                continue
            if frame is not None and not frame.empty:
                return frame
        raise RuntimeError("所有股票列表数据源均失败：\n" + "\n".join(errors))

    def _stock_list_official(self, ak) -> pd.DataFrame | None:
        fetch = self._attr(ak, "stock_info_a_code_name", "交易所股票列表接口")
        frame = fetch()
        if frame is None or frame.empty:
            return None
        return self._normalize_stock_list(
            self._extract(frame, {"code": "symbol", "name": "name"}, "stock_info_a_code_name")
        )

    def _stock_list_em(self, ak) -> pd.DataFrame | None:
        fetch = self._attr(ak, "stock_zh_a_spot_em", "东财 A 股现货快照接口")
        frame = fetch()
        if frame is None or frame.empty:
            return None
        return self._normalize_stock_list(
            self._extract(frame, {"代码": "symbol", "名称": "name"}, "stock_zh_a_spot_em")
        )

    @staticmethod
    def _normalize_stock_list(frame: pd.DataFrame) -> pd.DataFrame:
        result = frame[["symbol", "name"]].copy()
        result["symbol"] = result["symbol"].astype(str)
        result = result[result["symbol"].str.fullmatch(r"\d{6}")]
        return result.sort_values("symbol").reset_index(drop=True)

    def trading_calendar(self) -> pd.DataFrame:
        """A 股交易日历(新浪):T+1 与缺口检查基准。

        返回列:date(YYYY-MM-DD), is_trading_day(恒为 1,接口只返回交易日);
        覆盖历史与当年全年,按日期升序去重。
        """
        ak = self._require_akshare()
        # AkShare 1.20.7x 将 tool_trade_date_hist_sina 更名为 calendar_trade_date_hist_sina,
        # 新名优先,旧名回退,兼容旧版 akshare;两者返回格式一致。
        fetch = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(
            ak, "tool_trade_date_hist_sina", None
        )
        if fetch is None:
            raise RuntimeError("当前 akshare 版本缺少交易日历接口,请升级: pip install -U akshare")
        frame = fetch()
        if frame is None or frame.empty:
            raise RuntimeError("交易日历返回为空,数据源可能限流,稍后重试")
        dates = pd.to_datetime(frame["trade_date"], errors="coerce").dropna()
        result = pd.DataFrame({"date": dates.dt.strftime("%Y-%m-%d"), "is_trading_day": 1})
        return result.drop_duplicates("date").sort_values("date").reset_index(drop=True)

    def valuation_indicators(self, symbol: str) -> pd.DataFrame:
        """单只股票的历史估值指标,归一化为 date/pe_ttm/pb(dv_ttm 可选列)。

        回退链(原乐咕 stock_a_indicator_lg 已被 akshare 1.20.x 移除):
        - 东方财富 stock_value_em:一个接口返回全部历史的 PE(TTM)/市净率。
        - 百度 stock_zh_valuation_baidu:按指标分别请求(市盈率(TTM)、市净率,
          近五年日频),按日期对齐合并;历史长度短于东财,作为兜底。

        dv_ttm 由"分红明细 × 不复权收盘价"在线推导(东财 -> 新浪分红史,
        见 _add_dividend_yield);属尽力增强,任一环节失败只省略该列,
        不影响 PE/PB 输出。CSV 模式仍可自带 dv_ttm 列。
        """
        ak = self._require_akshare()
        self._validate_symbol(symbol)
        errors: list[str] = []
        saw_empty = False
        for name, fetch in (
            ("东方财富", lambda: self._valuation_em(ak, symbol)),
            ("百度", lambda: self._valuation_baidu(ak, symbol)),
        ):
            try:
                frame = fetch()
            except Exception as exc:
                errors.append(f"[{name}] {exc}")
                continue
            if frame is not None and not frame.empty:
                frame = frame[[c for c in _VALUATION_COLUMNS if c in frame.columns]]
                # 股息率尽力增强:失败时原样返回(少一列),不让附加指标拖垮主输出
                return self._add_dividend_yield(ak, symbol, frame)
            saw_empty = True
        if errors:
            raise RuntimeError("所有估值数据源均失败：\n" + "\n".join(errors)) from None
        if saw_empty:
            return pd.DataFrame(columns=_VALUATION_COLUMNS)
        raise RuntimeError("没有可用的估值数据源,请升级 akshare: pip install -U akshare")

    @staticmethod
    def _finalize_valuation(frame: pd.DataFrame) -> pd.DataFrame:
        """估值序列公共清洗:日期归一 YYYY-MM-DD、数值化、按日期升序。"""
        frame = frame.copy()
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        frame = frame.dropna(subset=["date"])
        for column in ("pe_ttm", "pb", "dv_ttm"):
            if column in frame.columns:
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
        return frame.sort_values("date").reset_index(drop=True)

    def _valuation_em(self, ak, symbol: str) -> pd.DataFrame | None:
        fetch = self._attr(ak, "stock_value_em", "东财估值分析接口")
        frame = fetch(symbol=symbol)
        if frame is None or frame.empty:
            return None
        result = self._extract(
            frame,
            {"数据日期": "date", "PE(TTM)": "pe_ttm", "市净率": "pb"},
            api_name="stock_value_em",
        )
        return self._finalize_valuation(result)

    def _valuation_baidu(self, ak, symbol: str) -> pd.DataFrame | None:
        fetch = self._attr(ak, "stock_zh_valuation_baidu", "百度估值接口")
        series: dict[str, pd.Series] = {}
        for indicator, target in (("市盈率(TTM)", "pe_ttm"), ("市净率", "pb")):
            frame = fetch(symbol=symbol, indicator=indicator, period="近五年")
            if frame is not None and not frame.empty:
                series[target] = frame.set_index(pd.to_datetime(frame["date"]))["value"]
        if not series:
            return None
        # 两个指标的日期轴不保证逐日对齐,DataFrame 构造自动外连接,再丢弃全空行
        merged = pd.DataFrame(series).dropna(how="all")
        return self._finalize_valuation(merged.reset_index(names="date"))

    # ---- 股息率 TTM:分红明细(东财 -> 新浪)× 不复权收盘价 ----

    def _add_dividend_yield(self, ak, symbol: str, frame: pd.DataFrame) -> pd.DataFrame:
        """给估值序列附加 dv_ttm 列:近 365 天每股现金分红 / 当日收盘价 × 100。

        必须用不复权收盘价——前复权价已把历史分红除权效应摊进价格,
        再除以未调整的分红金额会双重折算,股息率会被系统性低估。
        任何环节失败都静默跳过(返回不含 dv_ttm 的原 frame)。
        """
        try:
            dividends = self._dividends(ak, symbol)
            if dividends is None or dividends.empty:
                return frame
            start = frame["date"].min().replace("-", "")
            end = frame["date"].max().replace("-", "")
            prices = self._daily(ak, symbol, start, end, adjust="")
            if prices is None or prices.empty:
                return frame
            close = (
                pd.Series(
                    pd.to_numeric(prices["close"], errors="coerce").to_numpy(),
                    index=pd.to_datetime(prices["date"]),
                )
                .sort_index()
                .dropna()
            )
            # 累计分红阶梯线;TTM 派发 = asof(今天) - asof(一年前)
            # 显式固化 DatetimeIndex:Series 构造后 stub 会把 index 泛化为 Index[Any],
            # 日期减法与 strftime 都是 DatetimeIndex 独有的能力
            dates: pd.DatetimeIndex = pd.DatetimeIndex(close.index)
            lag_dates = dates - pd.Timedelta(days=365)
            cum = dividends.sort_index().cumsum()
            # as-of 取值的 pandas 3 正确姿势:reindex(method="ffill") 已移除,
            # 而 .reindex(目标).ffill() 只在目标轴内前向填充——目标日期全是新标签,
            # 没有可继承的值,结果退化为全 NaN。必须先在"源 ∪ 目标"完整轴上 ffill,
            # 再回取目标标签,才是"取不晚于该日的最近值"的 as-of 语义。
            curve = cum.reindex(cum.index.union(dates).union(lag_dates)).ffill()
            # 今天与一年前两条曲线标签轴不同,Series 减法会外并翻倍,按位置相减
            now = curve.reindex(dates).fillna(0.0).to_numpy()
            lag = curve.reindex(lag_dates).fillna(0.0).to_numpy()
            yields = pd.Series(
                (now - lag) / close.to_numpy() * 100, index=dates.strftime("%Y-%m-%d")
            )
            frame["dv_ttm"] = frame["date"].map(yields)
            return frame
        except Exception:  # 股息率是增量能力,分红/行情接口问题不应拖垮估值主链路
            return frame

    def _dividends(self, ak, symbol: str) -> pd.Series | None:
        """每股现金分红时间线:index=除权除息日(Timestamp),value=每股派息(元,税前)。

        回退链:东财 stock_fhps_detail_em -> 新浪 stock_history_dividend_detail,
        两家口径都是"每 10 股派 X 元",统一除以 10;
        未实施的分红预案没有除权除息日,dropna 后自然被剔除。
        """
        # 各源独立 try/except:东财限流仍应尝试新浪;全部失败由调用方静默降级
        em = getattr(ak, "stock_fhps_detail_em", None)
        if em is not None:
            try:
                series = self._cash_dividends(
                    em(symbol=symbol), "除权除息日", "现金分红-现金分红比例"
                )
                if series is not None and not series.empty:
                    return series
            except Exception:
                pass
        sina = getattr(ak, "stock_history_dividend_detail", None)
        if sina is not None:
            try:
                series = self._cash_dividends(
                    sina(symbol=symbol, indicator="分红"), "除权除息日", "派息"
                )
                if series is not None and not series.empty:
                    return series
            except Exception:
                pass
        return None

    @staticmethod
    def _cash_dividends(
        frame: pd.DataFrame | None, date_col: str, ratio_col: str
    ) -> pd.Series | None:
        """从分红明细表提取(除权日, 每股派息),同一除权日多条时合并求和。"""
        if frame is None or frame.empty or date_col not in frame.columns:
            return None
        if ratio_col not in frame.columns:
            return None
        cleaned = pd.DataFrame(
            {
                "ex_date": pd.to_datetime(frame[date_col], errors="coerce"),
                "dps": pd.to_numeric(frame[ratio_col], errors="coerce") / 10,
            }
        ).dropna()
        return cleaned.groupby("ex_date")["dps"].sum()

    def dividend_events(self, symbol: str) -> pd.DataFrame:
        """单股分红送转事件全史(东财 stock_fhps_detail_em),归一化为 dividends 表口径。

        东财口径"每 10 股":派息/送股/转增统一 ÷10 转每股;方案进度映射
        announced/approved/implemented;"不分配不转增"行跳过。
        source_event_id 以 (报告期, 预案公告日) 锚定,同一方案多阶段推进
        不会被当成多笔分红(入库端按该键幂等更新)。
        无分红记录的股票东财返回 result=null,akshare 会抛 TypeError,视为空表。
        """
        ak = self._require_akshare()
        self._validate_symbol(symbol)
        fetch = self._attr(ak, "stock_fhps_detail_em", "东财分红送配详情")
        try:
            frame = fetch(symbol=symbol)
        except TypeError:
            return pd.DataFrame()
        if frame is None or frame.empty:
            return pd.DataFrame()
        mapping = {
            "报告期": "report_period",
            "预案公告日": "plan_date",
            "最新公告日期": "latest_date",
            "股权登记日": "record_date",
            "除权除息日": "ex_date",
            "方案进度": "progress",
            "现金分红-现金分红比例": "cash_per_10",
            "送转股份-送股比例": "bonus_per_10",
            "送转股份-转股比例": "transfer_per_10",
        }
        extracted = self._extract(frame, mapping, "stock_fhps_detail_em")
        for column in ("report_period", "plan_date", "latest_date", "record_date", "ex_date"):
            extracted[column] = pd.to_datetime(extracted[column], errors="coerce").dt.strftime(
                "%Y-%m-%d"
            )
        for column in ("cash_per_10", "bonus_per_10", "transfer_per_10"):
            extracted[column] = pd.to_numeric(extracted[column], errors="coerce").fillna(0.0) / 10
        extracted = extracted[
            (extracted["cash_per_10"] > 0)
            | (extracted["bonus_per_10"] > 0)
            | (extracted["transfer_per_10"] > 0)
        ].reset_index(drop=True)
        if extracted.empty:
            return pd.DataFrame()
        announcement = extracted["plan_date"].fillna(extracted["latest_date"])

        def status_of(text: object) -> str:
            text = str(text)
            if "实施" in text:
                return "implemented"
            if "股东大会" in text:
                return "approved"
            return "announced"

        result = pd.DataFrame(
            {
                "symbol": symbol,
                "announcement_date": announcement,
                "record_date": extracted["record_date"],
                "ex_date": extracted["ex_date"],
                "cash_dividend_per_share": extracted["cash_per_10"],
                "bonus_shares": extracted["bonus_per_10"],
                "transfer_shares": extracted["transfer_per_10"],
                "status": extracted["progress"].map(status_of),
                "source": "akshare",
                "source_event_id": (
                    symbol
                    + ":"
                    + extracted["report_period"].fillna("")
                    + ":"
                    + announcement.fillna("")
                ),
            }
        )
        return result.drop_duplicates("source_event_id", keep="last").reset_index(drop=True)

    # ---- 全市场横截面:单次批量请求,不逐只股票拉取 ----

    def earnings_cross_section(self, period: str) -> pd.DataFrame:
        """全市场业绩报表横截面(东财 stock_yjbb_em),一股一行,同一报告期。

        period 为报告期 YYYYMMDD(如 20250930)。源接口同比/环比/ROE/毛利率为
        百分数,统一除以 100 转为小数口径;announcement_date 为最新公告日,
        可用于 point-in-time 校验。
        """
        ak = self._require_akshare()
        if len(period) != 8 or not period.isdigit():
            raise ValueError("period must use YYYYMMDD format")
        fetch = self._attr(ak, "stock_yjbb_em", "东财业绩报表接口")
        try:
            frame = fetch(date=period)
        except TypeError:
            # 未披露/无数据的报告期接口返回 result=None,akshare 内部抛
            # TypeError('NoneType' object is not subscriptable);归一化为空表,
            # 由调用方按"无数据报告期"处理,不中断整批回填
            return pd.DataFrame(columns=_EARNINGS_COLUMNS)
        if frame is None or frame.empty:
            return pd.DataFrame(columns=_EARNINGS_COLUMNS)
        mapping = {
            "股票代码": "symbol",
            "股票简称": "name",
            "所处行业": "industry",
            "每股收益": "eps",
            "营业总收入-营业总收入": "revenue",
            "营业总收入-同比增长": "revenue_yoy",
            "营业总收入-季度环比增长": "revenue_qoq",
            "净利润-净利润": "net_profit",
            "净利润-同比增长": "net_profit_yoy",
            "净利润-季度环比增长": "net_profit_qoq",
            "每股净资产": "bps",
            "净资产收益率": "roe",
            "每股经营现金流量": "cashflow_ps",
            "销售毛利率": "gross_margin",
            "最新公告日期": "announcement_date",
        }
        result = self._extract(frame, mapping, "stock_yjbb_em")
        percent_columns = (
            "revenue_yoy",
            "revenue_qoq",
            "net_profit_yoy",
            "net_profit_qoq",
            "roe",
            "gross_margin",
        )
        for column in percent_columns:
            result[column] = pd.to_numeric(result[column], errors="coerce") / 100
        for column in ("eps", "revenue", "net_profit", "bps", "cashflow_ps"):
            result[column] = pd.to_numeric(result[column], errors="coerce")
        result["symbol"] = result["symbol"].astype(str)
        return result.sort_values("symbol").reset_index(drop=True)

    def market_snapshot(self) -> pd.DataFrame:
        """全市场当日实时快照(东财 stock_zh_a_spot_em):价格/动态PE/PB/市值等。

        停牌或无成交标的的最新价等字段可能为 "-",统一转为 NaN。
        仅反映"当前"交易日;历史某日的价格横截面无批量接口,需逐只拉日线。
        """
        ak = self._require_akshare()
        fetch = self._attr(ak, "stock_zh_a_spot_em", "东财 A 股现货快照接口")
        if _em_blocked():
            minutes = int((_em_cooldown_until - time.time()) / 60) + 1
            raise RuntimeError(f"东财 push2 限流冷却中(约 {minutes} 分钟后可重试),期间请勿反复尝试")
        try:
            frame = fetch()
        except Exception as exc:
            _note_em_error(exc)
            # 与 _daily/stock_list 同款契约:底层异常(限流/断连/接口变更)
            # 统一转为 RuntimeError,由 CLI 的既有 catch 给出友好提示
            raise RuntimeError(f"东财现货快照请求失败（可能是限流，稍后重试）：{exc}") from exc
        if frame is None or frame.empty:
            return pd.DataFrame(columns=_SNAPSHOT_COLUMNS)
        mapping = {
            "代码": "symbol",
            "名称": "name",
            "最新价": "close",
            "涨跌幅": "change_pct",
            "成交量": "volume",
            "成交额": "amount",
            "换手率": "turnover_rate",
            "市盈率-动态": "pe_dynamic",
            "市净率": "pb",
            "总市值": "total_mv",
            "流通市值": "float_mv",
        }
        result = self._extract(frame, mapping, "stock_zh_a_spot_em")
        for column in mapping.values():
            if column not in ("symbol", "name"):
                result[column] = pd.to_numeric(result[column], errors="coerce")
        result["symbol"] = result["symbol"].astype(str)
        return result.sort_values("symbol").reset_index(drop=True)
