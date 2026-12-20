import { useState } from "react";
import { get, post } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import EquityChart from "../components/EquityChart.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

export default function BacktestTab() {
  const [rows, setRows] = useState(null);
  const [params, setParams] = useState({
    fast_window: 2, slow_window: 4, commission_rate: 0.00025,
    stamp_duty_rate: 0.0005, slippage_rate: 0.001, price_limit_pct: 10,
  });
  const { data, error, loading, run } = useTask();
  const loadSample = async () => {
    const table = await get("/samples/prices");
    setRows(table.rows.map((row) => Object.fromEntries(table.columns.map((c, i) => [c, row[i]]))));
  };
  const setParam = (key) => (e) => setParams({ ...params, [key]: Number(e.target.value) });
  const submit = () =>
    run(() => post("/backtest", { rows, ...params, price_limit_pct: params.price_limit_pct || null }));
  const pct = (value) => `${(value * 100).toFixed(2)}%`;
  return (
    <section>
      <div className="toolbar">
        <button onClick={loadSample}>加载示例价格</button>
        {rows && <span className="muted">{rows.length} 个交易日</span>}
        <button onClick={submit} disabled={!rows || loading}>运行回测</button>
      </div>
      <div className="toolbar">
        <label>快线<input type="number" min="1" value={params.fast_window} onChange={setParam("fast_window")} /></label>
        <label>慢线<input type="number" min="2" value={params.slow_window} onChange={setParam("slow_window")} /></label>
        <label>佣金<input type="number" step="0.0001" value={params.commission_rate} onChange={setParam("commission_rate")} /></label>
        <label>印花税<input type="number" step="0.0001" value={params.stamp_duty_rate} onChange={setParam("stamp_duty_rate")} /></label>
        <label>滑点<input type="number" step="0.0001" value={params.slippage_rate} onChange={setParam("slippage_rate")} /></label>
        <label>涨跌停%<input type="number" step="1" value={params.price_limit_pct} onChange={setParam("price_limit_pct")} /></label>
      </div>
      <Loading loading={loading} />
      <ErrorNote error={error} />
      {data && (
        <>
          <SummaryCards
            items={[
              ["策略累计收益", pct(data.summary.strategy_return)],
              ["基准累计收益", pct(data.summary.benchmark_return)],
            ]}
          />
          <EquityChart table={data.table} />
          <DataTable table={data.table} maxRows={15} />
        </>
      )}
    </section>
  );
}
