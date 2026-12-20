import { useState } from "react";
import { get, post } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

function records(table) {
  return table.rows.map((row) => Object.fromEntries(table.columns.map((c, i) => [c, row[i]])));
}

export default function PortfolioTab() {
  const [input, setInput] = useState(null);
  const { data, error, loading, run } = useTask();
  const loadSample = async () => {
    const [holdings, prices] = await Promise.all([
      get("/samples/holdings"),
      get("/samples/portfolio_prices"),
    ]);
    setInput({ holdings: records(holdings), prices: records(prices) });
  };
  const submit = () => run(() => post("/portfolio", input));
  const pct = (value) => `${(value * 100).toFixed(2)}%`;
  return (
    <section>
      <div className="toolbar">
        <button onClick={loadSample}>加载示例组合</button>
        <button onClick={submit} disabled={!input || loading}>计算持仓与风险</button>
        {input && <span className="muted">{input.holdings.length} 个持仓</span>}
      </div>
      <Loading loading={loading} />
      <ErrorNote error={error} />
      {data && (
        <>
          <h3>持仓快照</h3>
          <DataTable table={data.snapshot} />
          {data.summary && (
            <>
              <SummaryCards
                items={[
                  ["累计收益", pct(data.summary.cumulative_return)],
                  ["年化波动", pct(data.summary.annual_volatility)],
                  ["最大回撤", pct(data.summary.max_drawdown)],
                  ["集中度 HHI", data.summary.concentration_hhi.toFixed(3)],
                ]}
              />
              <h3>收益归因</h3>
              <DataTable table={data.attribution} />
            </>
          )}
        </>
      )}
    </section>
  );
}
