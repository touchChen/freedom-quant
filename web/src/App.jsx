import { useState } from "react";
import StocksTab from "./tabs/StocksTab.jsx";
import HistoryTab from "./tabs/HistoryTab.jsx";
import FundamentalsTab from "./tabs/FundamentalsTab.jsx";
import ValuationTab from "./tabs/ValuationTab.jsx";
import RankTab from "./tabs/RankTab.jsx";
import BacktestTab from "./tabs/BacktestTab.jsx";
import ShortTermTab from "./tabs/ShortTermTab.jsx";
import PortfolioTab from "./tabs/PortfolioTab.jsx";
import AccountTab from "./tabs/AccountTab.jsx";
import DataTab from "./tabs/DataTab.jsx";
import StrategyTab from "./tabs/StrategyTab.jsx";

const TABS = [
  { key: "stocks", label: "股票列表", component: StocksTab },
  { key: "history", label: "行情", component: HistoryTab },
  { key: "fundamentals", label: "财务与增速", component: FundamentalsTab },
  { key: "valuation", label: "估值分位", component: ValuationTab },
  { key: "rank", label: "多因子排名", component: RankTab },
  { key: "backtest", label: "策略回测", component: BacktestTab },
  { key: "strategy", label: "策略评估", component: StrategyTab },
  { key: "shortterm", label: "短线扫描", component: ShortTermTab },
  { key: "portfolio", label: "组合跟踪", component: PortfolioTab },
  { key: "account", label: "实盘账户", component: AccountTab },
  { key: "data", label: "数据管理", component: DataTab },
];

export default function App() {
  const [active, setActive] = useState("stocks");
  const Current = TABS.find((tab) => tab.key === active).component;
  return (
    <div className="layout">
      <aside>
        <h1>FreedomQuant</h1>
        <p className="muted">A 股研究工作台</p>
        <nav>
          {TABS.map((tab) => (
            <button
              key={tab.key}
              className={tab.key === active ? "nav-active" : ""}
              onClick={() => setActive(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </nav>
        <p className="muted disclaimer">仅用于学习与研究，不构成投资建议。</p>
      </aside>
      <main>
        <Current />
      </main>
    </div>
  );
}
