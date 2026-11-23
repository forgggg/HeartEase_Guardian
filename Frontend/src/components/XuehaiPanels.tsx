import { xuehaiStudent } from "../data/xuehai";

/** 学海右侧：学生学业画像 + 未通过课程 + 重点关注 + 帮扶任务清单（设计稿 page07-09） */
export default function XuehaiPanels() {
  const student = xuehaiStudent;
  const warnCls =
    student.warnLevel === "红色" ? "down" : student.warnLevel === "橙色" ? "warn" : "ok";

  return (
    <aside className="info-col">
      <div className="panel">
        <h3>👤 学生学业画像</h3>
        <div className="student-card">
          <div className="avatar-lg">{student.name.slice(0, 1)}</div>
          <div>
            <div className="name">
              {student.name}
              <span className={`status-badge ${student.warnLevel === "黄色" ? "warn" : "ok"}`}>
                学业预警 · {student.warnLevel}
              </span>
            </div>
            <div className="sub">
              学号 {student.id}
              <br />
              {student.className} · {student.college}
            </div>
          </div>
        </div>

        <div className="metric-grid" style={{ marginTop: 12 }}>
          <div className="metric">
            <div className="label">GPA</div>
            <div className={`value ${warnCls}`}>
              {student.gpa.toFixed(2)}
              <span className="delta">{student.gpaDelta > 0 ? "+" : ""}{student.gpaDelta.toFixed(2)}</span>
            </div>
          </div>
          <div className="metric">
            <div className="label">已获学分</div>
            <div className="value">
              {student.creditsGot}
              <span style={{ fontSize: 12, color: "var(--text-sub)" }}>
                {" "}
                / {student.creditsTotal}
              </span>
            </div>
          </div>
          <div className="metric">
            <div className="label">近 8 周缺勤</div>
            <div className="value down">{student.absentCount} 次</div>
          </div>
          <div className="metric">
            <div className="label">作业按时率</div>
            <div className="value warn">{student.homeworkRate}%</div>
          </div>
        </div>
        <div className="note-line">{student.courseImpact}</div>
      </div>

      <div className="panel">
        <h3>📉 未通过 / 偏低课程</h3>
        <table className="mini-table">
          <thead>
            <tr>
              <th>课程名称</th>
              <th>课程性质</th>
              <th>当前状态</th>
            </tr>
          </thead>
          <tbody>
            {student.failedCourses.map((course) => (
              <tr key={course.name}>
                <td>{course.name}</td>
                <td>{course.type}</td>
                <td>
                  <span className={`tag ${course.status === "未通过" ? "red" : "orange"}`}>
                    {course.status}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel">
        <h3>🎯 重点关注事项</h3>
        {student.keyPoints.map((point) => (
          <div className="item-card" key={point.title}>
            <div className="row1">
              <span className={`priority ${point.priority === "高优先" ? "high" : "keep"}`}>
                {point.priority}
              </span>
              {point.title}
            </div>
            <div className="row2">{point.detail}</div>
            <div style={{ marginTop: 6, display: "flex", gap: 6 }}>
              {point.tags.map((tag) => (
                <span className="tag blue" key={tag}>
                  {tag}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>

      <div className="panel">
        <h3>✅ 帮扶任务清单</h3>
        {student.taskList.map((task) => (
          <div className="item-card" key={task.title}>
            <div className="row1">{task.title}</div>
            <div className="row2">
              {task.detail}
              <br />
              <span style={{ color: "var(--orange)" }}>⏰ {task.deadline}</span>
              <br />
              依据：{task.basis}
            </div>
          </div>
        ))}
        <div className="job-actions" style={{ marginTop: 10 }}>
          <button className="primary">确认并转交烽火</button>
          <button>保存草稿</button>
        </div>
      </div>
    </aside>
  );
}
