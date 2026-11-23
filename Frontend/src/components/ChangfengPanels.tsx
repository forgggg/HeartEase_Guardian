import { useNavigate } from "react-router-dom";

interface TodoItem {
  student: string;
  source: string;
  deadline: string;
  status: string;
  action: string;
}

const TODOS: TodoItem[] = [
  { student: "林知远", source: "烽火", deadline: "明天", status: "待处理", action: "去处理" },
  { student: "侯明礼", source: "学海", deadline: "周五", status: "待确认", action: "查看" },
  { student: "李林峰", source: "心港", deadline: "9月10日", status: "进行中", action: "记录" },
];

const ABILITIES = [
  { icon: "🛡️", name: "明鉴", desc: "身份档案", disabled: true },
  { icon: "📚", name: "学海", desc: "学业帮扶", path: "/xuehai" },
  { icon: "💙", name: "心港", desc: "关怀支持", disabled: true },
  { icon: "📜", name: "问典", desc: "制度依据", disabled: true },
  { icon: "🧭", name: "鹏程", desc: "就业支持", path: "/pengcheng" },
  { icon: "🔥", name: "烽火", desc: "预警跟进", disabled: true },
];

/** 长风首页右侧：预警直达 + 待办统管 + 能力矩阵（对应设计稿 page04） */
export default function ChangfengPanels() {
  const navigate = useNavigate();
  return (
    <aside className="info-col">
      <div className="panel">
        <h3>🚨 重点预警</h3>
        <div className="item-card" style={{ borderColor: "#f2c9c9", background: "#fffafa" }}>
          <div className="row1">
            <span className="priority high">高风险</span>
            <span>林知远 · 学业与考勤组合风险</span>
          </div>
          <div className="row2">建议 48 小时内完成首次谈话。</div>
          <div className="job-actions">
            <button className="primary">立即处理</button>
            <button>查看详情</button>
          </div>
        </div>
      </div>

      <div className="panel">
        <h3>📋 待办统管</h3>
        <table className="mini-table">
          <thead>
            <tr>
              <th>学生</th>
              <th>来源</th>
              <th>截止</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {TODOS.map((todo) => (
              <tr key={todo.student + todo.source}>
                <td>{todo.student}</td>
                <td>{todo.source}</td>
                <td>{todo.deadline}</td>
                <td>
                  <button className="quick-chip" style={{ padding: "2px 10px" }}>
                    {todo.action}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="note-line">责任、时限、状态清晰，逐项闭环。</div>
      </div>

      <div className="panel">
        <h3>⚡ 能力矩阵 · 六大智能体集中入口</h3>
        <div className="metric-grid">
          {ABILITIES.map((ability) => (
            <button
              key={ability.name}
              className="metric"
              style={{
                border: ability.disabled ? "1px solid var(--line)" : "1px solid #bcd4f0",
                cursor: ability.disabled ? "not-allowed" : "pointer",
                textAlign: "left",
                opacity: ability.disabled ? 0.55 : 1,
                background: "#f8fafd",
              }}
              onClick={() => {
                if (ability.path) navigate(ability.path);
              }}
              title={ability.disabled ? "建设中" : `进入${ability.name}`}
            >
              <div style={{ fontSize: 18 }}>{ability.icon}</div>
              <div style={{ fontSize: 13, fontWeight: 700, marginTop: 4 }}>{ability.name}</div>
              <div style={{ fontSize: 11, color: "var(--text-sub)" }}>{ability.desc}</div>
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
}
