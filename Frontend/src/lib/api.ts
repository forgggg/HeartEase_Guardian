/**
 * 后端 API 客户端：/api 代理到 Backend/pc 的 FastAPI（127.0.0.1:8000）。
 * 后端未启动时自动降级为本地 mock（fallbackMatches 等），演示不受影响。
 */

import type { MatchResult, ResumeAnalysis, StudentBrief } from "../types";
import { fallbackMatches } from "../data/pengcheng";
import { resumeSuggestions } from "../data/pengcheng";

const BASE = "/api";
const HEADERS = { "X-User-Id": "teacher_001" };

const FALLBACK_STUDENTS: StudentBrief[] = [
  { id: "202210700001", name: "张晨", major: "计算机科学与技术", degree: "本科", class_name: "计算机科学与技术2201班" },
  { id: "202210700002", name: "李欣悦", major: "计算机科学与技术", degree: "本科", class_name: "计算机科学与技术2201班" },
  { id: "202210700003", name: "王宇航", major: "计算机科学与技术", degree: "本科", class_name: "计算机科学与技术2201班" },
];

async function getJson<T>(path: string, fallback: T): Promise<{ data: T; from: "api" | "mock" }> {
  try {
    const res = await fetch(`${BASE}${path}`, { headers: HEADERS });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = (await res.json()) as T;
    return { data, from: "api" };
  } catch {
    return { data: fallback, from: "mock" };
  }
}

export interface StudentsResult {
  students: StudentBrief[];
  from: "api" | "mock";
}

export async function fetchStudents(): Promise<StudentsResult> {
  const { data, from } = await getJson<StudentBrief[]>("/students", FALLBACK_STUDENTS);
  return { students: data, from };
}

export interface AlumniMatchResult {
  result: MatchResult;
  from: "api" | "mock";
}

export async function fetchAlumniMatch(
  studentId: string,
  topN = 5,
): Promise<AlumniMatchResult> {
  const fallback: MatchResult = {
    student_id: studentId,
    matches: fallbackMatches.slice(0, topN),
    generated_at: new Date().toLocaleString("zh-CN"),
  };
  const { data, from } = await getJson<MatchResult>(
    `/alumni/match/${studentId}?top_n=${topN}`,
    fallback,
  );
  return { result: data, from };
}

/** 简历诊断：后端 /resume/revise（multipart）；失败时降级 mock 建议 */
export async function reviseResume(
  file: File,
  targetRole: string,
): Promise<ResumeAnalysis & { from: "api" | "mock" }> {
  try {
    const form = new FormData();
    form.append("file", file);
    form.append("target_role", targetRole);
    form.append("student_id", "");
    const res = await fetch(`${BASE}/resume/revise`, {
      method: "POST",
      headers: { "X-User-Id": "teacher_001" },
      body: form,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return {
      id: data.id,
      filename: data.filename,
      target_role: data.target_role,
      findings: data.findings?.length ?? 0,
      score: data.quality?.score ?? 0,
      keywordCoverage: Math.round((data.quality?.keyword_coverage ?? 0) * 100),
      suggestions: (data.suggestions ?? []).map((s: { reason: string; revised: string }) => ({
        level: "中优先",
        problem: s.reason || "待优化",
        suggestion: s.revised || "",
      })),
      from: "api",
    };
  } catch {
    return {
      id: `anl_mock_${Date.now()}`,
      filename: file.name,
      target_role: targetRole || "自动化工程师",
      findings: resumeSuggestions.length,
      score: 58,
      keywordCoverage: 67,
      suggestions: resumeSuggestions,
      from: "mock",
    };
  }
}
