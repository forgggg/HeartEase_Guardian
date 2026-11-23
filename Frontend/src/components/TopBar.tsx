export default function TopBar({ breadcrumb, sub }: { breadcrumb: string; sub?: string }) {
  const today = new Date().toLocaleDateString("zh-CN", {
    year: "numeric",
    month: "long",
    day: "numeric",
    weekday: "long",
  });
  return (
    <header className="topbar">
      <div className="breadcrumb">
        我的学生 <span style={{ margin: "0 4px" }}>/</span> <b>{breadcrumb}</b>
        {sub && (
          <>
            {" "}
            <span style={{ margin: "0 4px" }}>/</span> {sub}
          </>
        )}
      </div>
      <div className="right">
        <span style={{ fontSize: 12, color: "var(--text-sub)" }}>{today}</span>
        <div className="user-chip">
          <div className="avatar">辅</div>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>张辅导员</div>
            <div style={{ fontSize: 11, color: "var(--text-sub)" }}>计算机学院</div>
          </div>
          <span className="verified-tag">身份已核验</span>
        </div>
      </div>
    </header>
  );
}
