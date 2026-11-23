import { useLocation, useNavigate } from "react-router-dom";

interface NavEntry {
  key: string;
  label: string;
  icon: string;
  path?: string;
  disabled?: boolean;
  badge?: string;
}

const NAV_MAIN: NavEntry[] = [
  { key: "home", label: "首页", icon: "🏠", path: "/" },
  { key: "students", label: "我的学生", icon: "👥", disabled: true },
  { key: "todo", label: "待办任务", icon: "📋", disabled: true, badge: "6" },
  { key: "warn", label: "预警中心", icon: "🚨", disabled: true, badge: "8" },
  { key: "log", label: "工作记录", icon: "🗂️", disabled: true },
];

const NAV_AGENTS: NavEntry[] = [
  { key: "mingjian", label: "明鉴 · 身份档案", icon: "🛡️", disabled: true },
  { key: "xuehai", label: "学海 · 学业帮扶", icon: "📚", path: "/xuehai" },
  { key: "xingang", label: "心港 · 关怀支持", icon: "💙", disabled: true },
  { key: "wendian", label: "问典 · 制度依据", icon: "📜", disabled: true },
  { key: "pengcheng", label: "鹏程 · 就业支持", icon: "🧭", path: "/pengcheng" },
  { key: "fenghuo", label: "烽火 · 预警跟进", icon: "🔥", disabled: true },
];

export default function Sidebar() {
  const navigate = useNavigate();
  const location = useLocation();
  const activeKey = location.pathname === "/" ? "home" : location.pathname.slice(1);

  function renderItem(entry: NavEntry) {
    const active = entry.key === activeKey;
    return (
      <button
        key={entry.key}
        className={`nav-item${active ? " active" : ""}${entry.disabled ? " disabled" : ""}`}
        onClick={() => {
          if (!entry.disabled && entry.path) navigate(entry.path);
          if (!entry.disabled && entry.key === "home") navigate("/");
        }}
        title={entry.disabled ? "建设中" : entry.label}
      >
        <span>{entry.icon}</span>
        <span>{entry.label}</span>
        {entry.badge && <span className="badge-dot">{entry.badge}</span>}
      </button>
    );
  }

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-logo">⛵</div>
        <div>
          <div className="brand-title">西理长风</div>
          <div className="brand-sub">学工超级智能体 · 辅导员工作台</div>
        </div>
      </div>

      <div className="nav-group">工作台</div>
      {NAV_MAIN.map(renderItem)}

      <div className="nav-group">专业智能体</div>
      {NAV_AGENTS.map(renderItem)}

      <div className="sidebar-footer">
        统一入口 · 按需协同
        <br />
        双通道校验 · 人工确认闭环
      </div>
    </aside>
  );
}
