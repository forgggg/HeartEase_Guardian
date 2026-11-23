/** 全局共享类型 */

export type AgentId = "长风" | "学海" | "鹏程";

export interface ChatMessage {
  id: string;
  role: "user" | "agent";
  agent?: AgentId;
  text: string;
  time: string;
  /** 模拟“已完成深度思考，用时 x 秒” */
  thinkingSeconds?: number;
  /** 回复附带的动作建议（查看明细 / 生成提纲等） */
  actions?: string[];
  done: boolean;
}

export interface StudentBrief {
  id: string;
  name: string;
  major: string;
  degree: string;
  class_name: string;
}

export interface Destination {
  type: "就业" | "升学" | "实习";
  organization: string;
  position: string;
  city: string;
}

export interface AlumniBrief {
  id: string;
  name: string;
  major: string;
  grad_year: string;
  destinations: Destination[];
  city: string;
  tags: string[];
}

export interface MatchDimension {
  name: string;
  score: number;
  weight: number;
  evidence: string;
}

export interface AlumniMatch {
  alumni: AlumniBrief;
  score: number;
  dimensions: MatchDimension[];
  summary: string;
}

export interface MatchResult {
  student_id: string;
  matches: AlumniMatch[];
  generated_at: string;
}

export interface ResumeSuggestion {
  level: "高优先" | "中优先";
  problem: string;
  suggestion: string;
}

export interface ResumeAnalysis {
  id: string;
  filename: string;
  target_role: string;
  findings: number;
  suggestions: ResumeSuggestion[];
  score: number;
  keywordCoverage: number;
}
