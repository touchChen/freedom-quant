"""AkShare 数据源适配层,内置多平台回退链以规避单点限流.

东方财富(push2 行情接口)对同一 IP 的短周期请求限流很严:被限流后
5~40 分钟不可用,而腾讯、新浪的同类接口限制宽松得多。因此:

- 日线行情:东方财富 -> 腾讯 -> 新浪,逐个尝试,返回前统一归一化列名与单位
  (成交量统一为"手",换手率/涨跌幅统一为百分数口径)。
- 财务报表:东方财富(三表接口)-> 新浪(利润表/资产负债表),
  两源都归一化为 `calculate_ratios` 所需的 5 个数值列后再做公共后处理。

任一源失败(限流、断连、接口改名、返回空)都记录错误并切换下一源;
全部失败时把各源错误聚合抛出,便于定位是网络问题还是接口变更。
"""

from __future__ import annotations

import pandas as pd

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

    def daily_history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """拉取日线(前复权),任一数据源失败自动切换下一个。

        注意:各源的复权基准日可能略有差异,跨源拼接的序列不保证绝对可比;
        同一次调用内始终来自同一数据源,单序列内部一致。
        """
        ak = self._require_akshare()
        self._validate_symbol(symbol)
        if len(start) != 8 or len(end) != 8:
            raise ValueError("Dates must use YYYYMMDD format")

        errors: list[str] = []
        saw_empty = False
        for name, fetch in (
            ("东方财富", lambda: self._daily_em(ak, symbol, start, end)),
            ("腾讯", lambda: self._daily_tx(ak, symbol, start, end)),
            ("新浪", lambda: self._daily_sina(ak, symbol, start, end)),
        ):
            try:
                frame = fetch()
            except Exception as exc:  # 限流/断连/接口变更等,记录后换源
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

    def _daily_em(self, ak, symbol: str, start: str, end: str) -> pd.DataFrame | None:
        # AkShare 1.20.46 将 stock_zh_a_hist 更名为 stock_zh_a_hist_em(数据源为东方财富)。
        # 新名不存在时回退旧名,兼容旧版 akshare;两者签名一致。
        fetch = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
        if fetch is None:
            raise RuntimeError("当前 akshare 版本缺少 A 股日线接口")
        frame = fetch(
            symbol=symbol, period="daily", start_date=start, end_date=end, adjust="qfq"
        )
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

    def _daily_tx(self, ak, symbol: str, start: str, end: str) -> pd.DataFrame | None:
        """腾讯日线:列名已是英文,但成交量单位是股、换手率是小数,需对齐东财口径。"""
        fetch = self._attr(ak, "stock_zh_a_hist_tx", "腾讯日线接口")
        frame = fetch(
            symbol=_plain_symbol(symbol), start_date=start, end_date=end, adjust="qfq"
        )
        if frame is None or frame.empty:
            return None
        frame = frame.rename(columns={"turnover": "turnover_rate"})
        frame["volume"] = frame["volume"] / 100  # 股 -> 手,与东财一致
        frame["turnover_rate"] = frame["turnover_rate"] * 100  # 小数 -> 百分数
        frame["change_pct"] = self._pct_change(frame["close"]) * 100
        return self._finalize_daily(frame)

    def _daily_sina(self, ak, symbol: str, start: str, end: str) -> pd.DataFrame | None:
        """新浪日线(stock_zh_a_hist_sina,旧版 akshare 里叫 stock_zh_a_daily)。"""
        fetch = getattr(ak, "stock_zh_a_hist_sina", None) or getattr(ak, "stock_zh_a_daily", None)
        if fetch is None:
            raise RuntimeError("当前 akshare 版本缺少新浪日线接口")
        frame = fetch(
            symbol=_plain_symbol(symbol), start_date=start, end_date=end, adjust="qfq"
        )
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

        :param symbol: 6 位 A 股代码,如 "600519"
        :param yearly: True 时只保留年报,便于跨年比较
        :param limit: 最多保留最近几个报告期(按报告期降序)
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
        merged = merged.sort_values("report_period", ascending=False).head(limit)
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
        "total_equity": ("归属于母公司股东权益合计", "归属于母公司所有者权益合计",
                         "所有者权益(或股东权益)合计", "所有者权益"),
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
        value_columns = ("revenue", "net_profit", "total_assets", "total_equity",
                         "total_liabilities")
        for column in value_columns:
            merged[column] = pd.to_numeric(merged[column], errors="coerce")
        merged["report_type"] = merged["report_period"].str[5:].map(
            {"12-31": "年报", "06-30": "中报", "03-31": "一季报", "09-30": "三季报"}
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
