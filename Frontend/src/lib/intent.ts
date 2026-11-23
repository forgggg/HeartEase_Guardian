/**
 * 长风 · 意图识别与路由（核心规则）
 *
 * 基本规则：长风只是一个总对话页面。根据对话内容判定：
 *   - 命中就业类关键词  → 流转到「鹏程 · 就业支持」页面
 *   - 命中学业类关键词  → 流转到「学海 · 学业帮扶」页面
 *   - 都未命中 / 平分   → 留在长风，由长风继续追问
 */

export type Intent = "pengcheng" | "xuehai" | "unknown";

export interface IntentMeta {
  name: string;
  path: string;
  reason: string;
  hint: string;
}

/** 就业支持（鹏程）关键词。注意：不含「工作」——它太宽泛，会误判“重点工作”等日常提问 */
export const PENGCHENG_KEYWORDS: string[] = [
  "就业", "签约", "三方", "offer", "岗位", "求职", "简历", "招聘", "面试",
  "实习", "薪资", "薪酬", "公司", "企业", "往届", "去向", "学长",
  "学姐", "推荐", "匹配", "应聘", "校招", "宣讲会",
];

/** 学业帮扶（学海）关键词 */
export const XUEHAI_KEYWORDS: string[] = [
  "成绩", "绩点", "gpa", "挂科", "学分", "课程", "学业", "考勤", "缺勤",
  "补修", "重修", "培养计划", "转专业", "排名", "不及格", "学习情况",
  "专业课", "作业", "补考",
];

export function classifyIntent(text: string): Intent {
  const t = text.toLowerCase();
  let pengcheng = 0;
  let xuehai = 0;
  for (const keyword of PENGCHENG_KEYWORDS) {
    if (t.includes(keyword)) pengcheng += 1;
  }
  for (const keyword of XUEHAI_KEYWORDS) {
    if (t.includes(keyword)) xuehai += 1;
  }
  if (pengcheng === 0 && xuehai === 0) return "unknown";
  if (pengcheng > xuehai) return "pengcheng";
  if (xuehai > pengcheng) return "xuehai";
  return "unknown";
}

export function hitKeywords(text: string, keywords: string[]): string[] {
  const t = text.toLowerCase();
  return keywords.filter((keyword) => t.includes(keyword));
}

export const INTENT_META: Record<Exclude<Intent, "unknown">, IntentMeta> = {
  pengcheng: {
    name: "鹏程 · 就业支持",
    path: "/pengcheng",
    reason: "命中就业类关键词",
    hint: "签约状态、岗位匹配、简历优化",
  },
  xuehai: {
    name: "学海 · 学业帮扶",
    path: "/xuehai",
    reason: "命中学业类关键词",
    hint: "成绩、学分、挂科、考勤分析",
  },
};
