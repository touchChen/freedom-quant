"""策略抽象契约:Advice 统一 schema + Strategy 协议 + 注册表.

设计见 docs/DESIGN.md 第一篇:策略只输出买卖"意图与强度",不含股数/
价格/现金操作;禁止目标价与预期收益;任何输出过 schema 校验,非法条目
拒收并记入 meta.rejected,不中断整体流程。每个策略一个模块,通过
``register`` 注册,CLI/Web/回放经 ``get_strategy`` 统一实例化。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import Any, Protocol

_SYMBOL_RE = re.compile(r"^\d{6}$")
_FORBIDDEN_ENTRY_KEYS = {"target_price", "expected_return", "shares", "price"}


@dataclass
class Advice:
    """策略当日观点:exits 清仓意图 + entries 买入优先级(按 score 降序)。"""

    day: str
    exits: list[dict[str, Any]] = field(default_factory=list)
    entries: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"day": self.day, "exits": self.exits, "entries": self.entries, "meta": self.meta}


def _valid_symbol(value: Any) -> bool:
    return isinstance(value, str) and bool(_SYMBOL_RE.match(value))


def validate_advice(advice: Advice) -> Advice:
    """逐条校验:非法 symbol/超范围 confidence/禁止字段 → 拒收进 meta.rejected。"""
    rejected: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for item in advice.entries:
        forbidden = _FORBIDDEN_ENTRY_KEYS & set(item)
        if not _valid_symbol(item.get("symbol")):
            rejected.append({**item, "reject_reason": "非法 symbol"})
        elif forbidden:
            rejected.append({**item, "reject_reason": f"禁止字段: {sorted(forbidden)}"})
        elif not isinstance(item.get("score"), (int, float)):
            rejected.append({**item, "reject_reason": "score 必须为数值"})
        elif item.get("confidence") is not None and not 0 <= float(item["confidence"]) <= 1:
            rejected.append({**item, "reject_reason": "confidence 需在 [0, 1]"})
        else:
            entries.append(item)
    exits: list[dict[str, Any]] = []
    for item in advice.exits:
        if not _valid_symbol(item.get("symbol")) or not item.get("reason"):
            rejected.append({**item, "reject_reason": "exit 需合法 symbol 与 reason"})
        else:
            exits.append(item)
    entries.sort(key=lambda item: item["score"], reverse=True)
    advice.entries = entries
    advice.exits = exits
    if rejected:
        advice.meta.setdefault("rejected", []).extend(rejected)
    return advice


class Strategy(Protocol):
    """策略协议:evaluate 只读 Context,输出经校验的 Advice。"""

    name: str
    params: dict[str, Any]

    def evaluate(self, ctx: Any) -> Advice: ...


_REGISTRY: dict[str, type] = {}


def register(cls: type) -> type:
    """类装饰器:按 cls.name 注册策略模块(重名覆盖,便于研究期替换)。"""
    name = getattr(cls, "name", None)
    if not name:
        raise ValueError("策略类必须定义 name 属性")
    _REGISTRY[name] = cls
    return cls


def get_strategy(name: str, params: dict[str, Any] | None = None) -> Strategy:
    if name not in _REGISTRY:
        known = ", ".join(sorted(_REGISTRY)) or "(空)"
        raise ValueError(f"未知策略 '{name}',已注册: {known}")
    return _REGISTRY[name](**(params or {}))


def list_strategies() -> list[dict[str, Any]]:
    result = []
    for name, cls in sorted(_REGISTRY.items()):
        doc = (cls.__doc__ or "").strip()
        if not doc:
            module = sys.modules.get(cls.__module__)
            doc = (getattr(module, "__doc__", "") or "").strip()
        first_line = doc.splitlines()[0] if doc else ""
        result.append({"name": name, "doc": first_line})
    return result
