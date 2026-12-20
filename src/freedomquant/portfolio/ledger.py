"""实盘台账:记录现金、持仓与成交流水,支持手动录入买卖.

状态持久化为 JSON(默认 data/processed/ledger.json,该目录已被 gitignore,
个人持仓不会入库)。内置 A 股约束:买入整手(100 股)、T+1(当日买入不可卖)、
佣金最低 5 元、卖出印花税。成本价为不含费用的加权均价,费用单独记入流水。
已实现净利含双边费用:买入费用随持仓累计,卖出时按股数占比分摊扣除,
保证绩效统计与真实资金变化一致。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_DUTY_RATE = 0.0005
LOT_SIZE = 100


def estimate_fee(amount: float, side: str) -> float:
    commission = max(MIN_COMMISSION, amount * COMMISSION_RATE)
    stamp = amount * STAMP_DUTY_RATE if side == "sell" else 0.0
    return round(commission + stamp, 2)


@dataclass
class Ledger:
    cash: float
    positions: list[dict] = field(default_factory=list)
    transactions: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Ledger:
        if not path.exists():
            raise ValueError(f"台账不存在: {path},请先执行 quant account init --cash ...")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            cash=float(data["cash"]),
            positions=data.get("positions", []),
            transactions=data.get("transactions", []),
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    def position(self, symbol: str) -> dict | None:
        return next((p for p in self.positions if p["symbol"] == symbol), None)

    def bought_on(self, symbol: str, day: str) -> float:
        return sum(
            t["shares"]
            for t in self.transactions
            if t["symbol"] == symbol and t["side"] == "buy" and t["date"] == day
        )

    def available_shares(self, symbol: str, day: str) -> float:
        position = self.position(symbol)
        if position is None:
            return 0.0
        return max(0.0, position["shares"] - self.bought_on(symbol, day))

    def record_fill(
        self,
        *,
        side: str,
        symbol: str,
        shares: float,
        price: float,
        day: str | None = None,
        fee: float | None = None,
    ) -> dict:
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if not symbol.isdigit() or len(symbol) != 6:
            raise ValueError("symbol must contain exactly 6 digits")
        if shares <= 0 or price <= 0:
            raise ValueError("shares and price must be positive")
        day = day or date.today().isoformat()
        amount = shares * price
        fee = estimate_fee(amount, side) if fee is None else float(fee)

        realized = None
        if side == "buy":
            if shares % LOT_SIZE:
                raise ValueError(f"买入股数必须为 {LOT_SIZE} 的整数倍(A 股整手)")
            total = amount + fee
            if total > self.cash + 1e-9:
                raise ValueError(f"现金不足: 需要 {total:.2f},可用 {self.cash:.2f}")
            position = self.position(symbol)
            if position is None:
                self.positions.append(
                    {"symbol": symbol, "shares": shares, "cost_price": price, "buy_fee": fee}
                )
            else:
                total_shares = position["shares"] + shares
                position["cost_price"] = (
                    position["shares"] * position["cost_price"] + amount
                ) / total_shares
                position["shares"] = total_shares
                position["buy_fee"] = position.get("buy_fee", 0.0) + fee
            self.cash -= total
        else:
            position = self.position(symbol)
            if position is None:
                raise ValueError(f"未持有 {symbol}")
            available = self.available_shares(symbol, day)
            if shares > available + 1e-9:
                raise ValueError(f"可卖不足: {symbol} 可卖 {available:.0f} 股(T+1,当日买入不可卖)")
            buy_fee_total = position.get("buy_fee", 0.0)
            allocated_buy_fee = buy_fee_total * shares / position["shares"]
            realized = (price - position["cost_price"]) * shares - fee - allocated_buy_fee
            position["buy_fee"] = buy_fee_total - allocated_buy_fee
            position["shares"] -= shares
            if position["shares"] <= 1e-9:
                self.positions.remove(position)
            self.cash += amount - fee

        transaction = {
            "date": day,
            "symbol": symbol,
            "side": side,
            "shares": shares,
            "price": price,
            "fee": fee,
            "cash_after": round(self.cash, 2),
        }
        if realized is not None:
            transaction["realized_pnl"] = round(realized, 2)
            transaction["buy_fee_allocated"] = round(allocated_buy_fee, 2)
        self.transactions.append(transaction)
        return transaction
