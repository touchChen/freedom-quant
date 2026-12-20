import { useState } from "react";
import { get } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading } from "../components/Feedback.jsx";
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { toRecords } from "../api.js";

const ymd = (value) => value.replaceAll("-", "");

const HEADERS = { volume: "成交量(万手)", amount: "成交额(亿元)" };
const FORMATTERS = {
  volume: (value) => (value === null || value === undefined ? "–" : (value / 1e4).toFixed(2)),
  amount: (value) => (value === null || value === undefined ? "–" : (value / 1e8).toFixed(2)),
};

export default function HistoryTab() {
  const [symbol, setSymbol] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [refresh, setRefresh] = useState(false);
  const [variant, setVariant] = useState("hfq");
  const { data, error, loading, run } = useTask();
  const load = () =>
    run(() =>
      get(`/history/${symbol.trim()}?start=${ymd(start)}&end=${ymd(end)}&adjust=all&refresh=${refresh}`)
    );
  const variants = data?.variants ?? {};
  const activeKey = variants[variant] ? variant : Object.keys(variants)[0];
  const active = variants[activeKey];
  const chart = active
    ? toRecords(active).map((row) => ({ date: String(row.date).slice(0, 10), close: row.close }))
    : [];
  const descTable = active ? { ...active, rows: [...active.rows].reverse() } : null;
  return (
    <section>
      <div className="toolbar">
        <label>代码<input value={symbol} placeholder="如 600031" onChange={(e) => setSymbol(e.target.value)} /></label>
        <label>起始<input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label>结束<input type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
        <label className="check">
          <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
          强制刷新(从接口抓取)
        </label>
        <button onClick={load} disabled={loading || !symbol.trim() || !start || !end}>读取日线</button>
      </div>
      <p className="muted">默认读本地数据库;库内无数据或勾选强制刷新时才联网抓取并入库。</p>
      <Loading loading={loading} />
      <ErrorNote error={error} />
      {active && (
        <div className="toolbar">
          {Object.keys(variants).map((key) => (
            <button
              key={key}
              className={key === activeKey ? "seg-active" : "seg"}
              onClick={() => setVariant(key)}
            >
              {key === "hfq" ? "后复权" : "不复权"}
            </button>
          ))}
          <span className="muted">共 {active.rows.length} 条,列表按日期倒序,每页 50 条</span>
        </div>
      )}
      {active && (
        <ResponsiveContainer width="100%" height={260}>
          <LineChart data={chart} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
            <CartesianGrid stroke="#2a3550" strokeDasharray="3 3" />
            <XAxis dataKey="date" stroke="#8fa3c8" fontSize={12} />
            <YAxis stroke="#8fa3c8" fontSize={12} domain={["auto", "auto"]} />
            <Tooltip contentStyle={{ background: "#101a30", border: "1px solid #2a3550" }} />
            <Line type="monotone" dataKey="close" stroke="#4da3ff" dot={false} name="收盘价" />
          </LineChart>
        </ResponsiveContainer>
      )}
      <DataTable table={descTable} pageSize={50} headers={HEADERS} formatters={FORMATTERS} />
    </section>
  );
}
