/**
 * 长风 · 意图识别路由 单元测试（核心规则）
 *
 * 运行：
 *   cd Frontend
 *   node <pnpm> test          （即 vitest run）
 *
 * 覆盖：就业类 → 鹏程；学业类 → 学海；未命中/平分 → unknown（留在长风）。
 */

import { describe, expect, it } from "vitest";
import {
  classifyIntent,
  hitKeywords,
  INTENT_META,
  PENGCHENG_KEYWORDS,
  XUEHAI_KEYWORDS,
} from "./intent";

describe("长风意图识别 → 路由判定", () => {
  it("就业类提问流转到鹏程", () => {
    const samples = [
      "最近自控221班于伟同学是否完成就业签约？",
      "结合往届就业信息和近期岗位情况，推荐适合的岗位，他想在西安。",
      "帮于伟同学优化一下简历。",
      "看看有没有合适的实习或offer，薪资好一点的",
    ];
    for (const text of samples) {
      expect(classifyIntent(text), text).toBe("pengcheng");
    }
  });

  it("学业类提问流转到学海", () => {
    const samples = [
      "请帮我查看王明鹏的基本学业情况。",
      "他的成绩和绩点怎么样？",
      "有哪些挂科课程和学分缺口需要关注？",
      "该同学近期考勤和缺勤情况如何？",
      "帮我分析一下培养计划与补修安排",
    ];
    for (const text of samples) {
      expect(classifyIntent(text), text).toBe("xuehai");
    }
  });

  it("未命中就业/学业关键词时留在长风", () => {
    const samples = [
      "你好",
      "今天有哪些重点工作？",
      "帮我看看这名学生",
      "把上次的谈话记录找出来",
    ];
    for (const text of samples) {
      expect(classifyIntent(text), text).toBe("unknown");
    }
  });

  it("就业与学业关键词平分时留在长风继续追问", () => {
    // 各命中 1 个关键词 → 平分，长风应继续追问而不是误路由
    expect(classifyIntent("看看成绩和就业情况")).toBe("unknown");
  });

  it("关键词大小写不敏感（gpa / offer）", () => {
    expect(classifyIntent("他的GPA是多少？")).toBe("xuehai");
    expect(classifyIntent("有没有合适的 OFFER")).toBe("pengcheng");
  });

  it("路由元信息完整：名称、路径、原因", () => {
    expect(INTENT_META.pengcheng.path).toBe("/pengcheng");
    expect(INTENT_META.xuehai.path).toBe("/xuehai");
    expect(INTENT_META.pengcheng.name).toContain("鹏程");
    expect(INTENT_META.xuehai.name).toContain("学海");
  });

  it("命中关键词可以列举（用于路由提示）", () => {
    expect(hitKeywords("他想签约，看看西安的岗位", PENGCHENG_KEYWORDS)).toContain("签约");
    expect(hitKeywords("绩点和挂科情况", XUEHAI_KEYWORDS)).toContain("绩点");
  });
});
