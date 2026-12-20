export function ErrorNote({ error }) {
  if (!error) return null;
  return <p className="error">出错了：{error}</p>;
}

export function Loading({ loading }) {
  if (!loading) return null;
  return <p className="muted">加载中…</p>;
}

export function SummaryCards({ items }) {
  return (
    <div className="cards">
      {items.map(([label, value]) => (
        <div className="card" key={label}>
          <span className="card-label">{label}</span>
          <span className="card-value">{value}</span>
        </div>
      ))}
    </div>
  );
}
