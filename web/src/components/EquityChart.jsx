import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { toRecords } from "../api.js";

export default function EquityChart({ table }) {
  const data = toRecords(table).map((row) => ({
    date: String(row.date).slice(0, 10),
    策略净值: row.strategy_equity,
    基准净值: row.benchmark_equity,
  }));
  return (
    <ResponsiveContainer width="100%" height={280}>
      <LineChart data={data} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
        <CartesianGrid stroke="#2a3550" strokeDasharray="3 3" />
        <XAxis dataKey="date" stroke="#8fa3c8" fontSize={12} />
        <YAxis stroke="#8fa3c8" fontSize={12} domain={["auto", "auto"]} />
        <Tooltip contentStyle={{ background: "#101a30", border: "1px solid #2a3550" }} />
        <Legend />
        <Line type="monotone" dataKey="策略净值" stroke="#4da3ff" dot={false} />
        <Line type="monotone" dataKey="基准净值" stroke="#f0a35e" dot={false} />
      </LineChart>
    </ResponsiveContainer>
  );
}
