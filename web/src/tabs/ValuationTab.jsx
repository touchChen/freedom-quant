import { useState } from "react";
import { get } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";
import { toRecords } from "../api.js";

const LABELS = { pe_ttm: "PE(TTM)", pb: "PB", dv_ttm: "股息率(TTM)" };

export default function ValuationTab() {
  const [symbol, setSymbol] = useState("600031");
  const [years, setYears] = useState(5);
  const { data, error, loading, run } = useTask();
  const load = () => run(() => get(`/valuation/${symbol}?years=${years}`));
  const percentiles = data ? toRecords(data.percentiles) : [];
  return (
    <section>
      <div className="toolbar">
        <label>代码<input value={symbol} onChange={(e) => setSymbol(e.target.value)} /></label>
        <label>
          历史窗口(年)
          <input type="number" min="0.1" step="0.5" value={years} onChange={(e) => setYears(e.target.value)} />
        </label>
        <button onClick={load} disabled={loading}>计算分位</button>
      </div>
      <Loading loading={loading} />
      <ErrorNote error={error} />
      {percentiles.length > 0 && (
        <SummaryCards
          items={percentiles.map((row) => [
            LABELS[row.metric] ?? row.metric,
            `${Number(row.current).toFixed(2)} · 分位 ${(row.percentile * 100).toFixed(1)}%`,
          ])}
        />
      )}
      <p className="muted">PE/PB 分位越低越便宜；股息率分位越高越便宜。</p>
      <DataTable table={data?.percentiles} />
    </section>
  );
}
