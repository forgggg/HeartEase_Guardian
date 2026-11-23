import { useEffect, useRef, useState } from "react";
import { fetchAlumniMatch, reviseResume } from "../lib/api";
import { pengchengStudent, recommendedJobs } from "../data/pengcheng";
import type { ResumeAnalysis } from "../types";

/** 鹏程右侧：学生卡 + 推荐岗位 + 历届去向匹配（真实接口优先）+ 简历优化（设计稿 page11-12） */
export default function PengchengPanels() {
  const student = pengchengStudent;
  const [matches, setMatches] = useState<Awaited<ReturnType<typeof fetchAlumniMatch>> | null>(null);
  const [resume, setResume] = useState<(ResumeAnalysis & { from: "api" | "mock" }) | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState("");

  useEffect(() => {
    // 历届去向匹配：优先走 Backend/pc 的 /alumni/match，失败自动降级 mock
    fetchAlumniMatch("202210700001", 3).then(setMatches);
  }, []);

  async function onFile(file: File | undefined) {
    if (!file) return;
    setFileName(file.name);
    setAnalyzing(true);
    const result = await reviseResume(file, "自动化工程师");
    setResume(result);
    setAnalyzing(false);
  }

  return (
    <aside className="info-col">
      <div className="panel">
        <h3>👤 学生就业画像</h3>
        <div className="student-card">
          <div className="avatar-lg">{student.name.slice(0, 1)}</div>
          <div>
            <div className="name">
              {student.name}
              <span className={`status-badge ${student.status === "未签约" ? "warn" : "ok"}`}>
                {student.status}
              </span>
            </div>
            <div className="sub">
              {student.className} · {student.major}
              <br />
              意向城市：{student.city}
            </div>
          </div>
        </div>
        <div className="metric-grid" style={{ marginTop: 12 }}>
          <div className="metric">
            <div className="label">GPA / 英语</div>
            <div className="value" style={{ fontSize: 14 }}>
              {student.gpa} · {student.cet}
            </div>
          </div>
          <div className="metric">
            <div className="label">项目 / 实习</div>
            <div className="value" style={{ fontSize: 14 }}>
              {student.projects} · {student.internship}
            </div>
          </div>
          <div className="metric">
            <div className="label">西安符合岗位</div>
            <div className="value ok">{student.xianJobs} 个</div>
          </div>
          <div className="metric">
            <div className="label">近 7 日新增</div>
            <div className="value">{student.newJobs7d} 个</div>
          </div>
        </div>
      </div>

      <div className="panel">
        <h3>
          🧭 推荐岗位<span className="count">（共 {recommendedJobs.length}）</span>
        </h3>
        {recommendedJobs.map((job) => (
          <div className="job-card" key={job.id}>
            <div className="title-row">
              <span className="job-title">{job.title}</span>
              <span className="match-badge">匹配度 {job.match}%</span>
            </div>
            <div className="job-meta">
              📍 {job.location} · 💰 {job.salary}
            </div>
            <div className="req-row">
              {job.requirements.map((req) => (
                <span className="req-tag" key={req}>
                  {req}
                </span>
              ))}
            </div>
            <div className="job-actions">
              <button className="primary">设为目标岗位</button>
              <button>查看岗位要求</button>
            </div>
          </div>
        ))}
        <div className="note-line">
          排序依据：专业课程 · 项目经历 · 地域意向 · 往届去向与当前招聘要求。
        </div>
      </div>

      <div className="panel">
        <h3>🎓 历届去向匹配{matches ? <span className="count">（{matches.from === "api" ? "真实接口" : "mock 降级"}）</span> : null}</h3>
        {matches ? (
          matches.result.matches.map((match) => (
            <div className="item-card" key={match.alumni.id}>
              <div className="row1">
                {match.alumni.name} · {match.alumni.grad_year}届
                <span className="match-badge" style={{ marginLeft: "auto", fontSize: 11 }}>
                  {match.score} 分
                </span>
              </div>
              <div className="row2">
                {match.alumni.destinations[0]?.organization} · {match.alumni.destinations[0]?.position}
                <br />
                <span style={{ color: "var(--blue)" }}>{match.summary}</span>
              </div>
            </div>
          ))
        ) : (
          <div className="row2" style={{ color: "var(--text-sub)" }}>
            正在读取历届去向库…
          </div>
        )}
      </div>

      <div className="panel">
        <h3>📄 简历优化</h3>
        <input
          ref={fileRef}
          type="file"
          accept=".pdf,.docx"
          style={{ display: "none" }}
          onChange={(e) => onFile(e.target.files?.[0])}
        />
        <div
          className={`file-upload${fileName ? " has-file" : ""}`}
          onClick={() => fileRef.current?.click()}
        >
          {analyzing
            ? "正在解析简历结构、识别主要问题…"
            : fileName
              ? `✅ ${fileName} 已上传（点击重新选择）`
              : "📎 一键上传简历（.pdf / .docx），智能诊断 + 量化评估"}
        </div>

        {resume && (
          <div style={{ marginTop: 12 }}>
            <div className="metric-grid" style={{ marginBottom: 10 }}>
              <div className="metric">
                <div className="label">简历质量分</div>
                <div className={`value ${resume.score >= 70 ? "ok" : "warn"}`}>{resume.score}</div>
              </div>
              <div className="metric">
                <div className="label">关键词匹配</div>
                <div className="value">{resume.keywordCoverage}%</div>
              </div>
            </div>
            {resume.suggestions.map((suggestion, index) => (
              <div
                className={`diagnosis-item ${suggestion.level === "高优先" ? "high" : ""}`}
                key={index}
              >
                <div className="d-title">
                  <span className={`priority ${suggestion.level === "高优先" ? "high" : "mid"}`}>
                    {suggestion.level}
                  </span>
                  {suggestion.problem}
                </div>
                <div className="d-body">建议：{suggestion.suggestion}</div>
              </div>
            ))}
            <div className="note-line">逐条对照原文、说明理由；美化稿可导出、过程可留痕。</div>
          </div>
        )}
      </div>
    </aside>
  );
}
