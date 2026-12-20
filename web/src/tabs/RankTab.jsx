import { useState } from "react";
import { get, post, toRecords } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading } from "../components/Feedback.jsx";

export default function RankTab() {
  const [rows, setRows] = useState(null);
  const [weightsText, setWeightsText] = useState("roe=0.6\npe_ttm=-0.4");
  const [top, setTop] = useState(10);
  const [period, setPeriod] = useState("20250930");
  const [neutralize, setNeutralize] = useState(true);
  const loader = useTask();
  const { data, error, loading, run } = useTask();

  const loadSample = () =>
    loader.run(async () => {
      const table = await get("/samples/factors");
      setRows(toRecords(table));
      setWeightsText("roe=0.6\npe_ttm=-0.4");
      return table;
    });

  const loadMarket = () =>
    loader.run(async () => {
      const table = await get(`/cross-section?period=${period}`);
      setRows(toRecords(table));
      setWeightsText("roe=0.6\nrevenue_yoy=0.4");
      return table;
    });

  const submit = () =>
    run(() => {
      const weights = {};
      for (const line of weightsText.split("\n")) {
        const [name, value] = line.split("=");
        if (name?.trim() && value) weights[name.trim()] = Number(value);
      }
      return post("/rank", { rows, weights, top: Number(top), neutralize });
    });

  return (
    <section>
      <div className="toolbar">
        <button onClick={loadSample} disabled={loader.loading}>加载示例横截面</button>
        <label>
          报告期
          <input value={period} onChange={(e) => setPeriod(e.target.value)} />
        </label>
        <button onClick={loadMarket} disabled={loader.loading}>获取全市场横截面</button>
        <label>
          前 N
          <input type="number" min="1" value={top} onChange={(e) => setTop(e.target.value)} />
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={neutralize}
            onChange={(e) => setNeutralize(e.target.checked)}
          />
          行业中性化
        </label>
        <button onClick={submit} disabled={!rows || loading}>运行排名</button>
        {rows && <span className="muted">{rows.length} 只股票</span>}
      </div>
      <label className="block">
        因子权重（每行 因子=权重，负权重表示越小越好；列名需与横截面一致）
        <textarea rows={4} value={weightsText} onChange={(e) => setWeightsText(e.target.value)} />
      </label>
      <Loading loading={loader.loading || loading} />
      <ErrorNote error={loader.error || error} />
      <DataTable table={data} maxRows={50} />
    </section>
  );
}
