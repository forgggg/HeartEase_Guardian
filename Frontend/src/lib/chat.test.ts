/**
 * 对话回复生成 单元测试
 * 覆盖：三个智能体的回复非空、带思考时长；鹏程/学海按场景返回不同话术。
 */

import { describe, expect, it } from "vitest";
import { replyFor } from "./chat";

describe("对话回复生成", () => {
  it("长风未命中意图时给出引导话术", () => {
    const reply = replyFor("长风", "你好");
    expect(reply.text.length).toBeGreaterThan(10);
    expect(reply.text).toContain("鹏程");
    expect(reply.text).toContain("学海");
    expect(reply.thinkingSeconds).toBeGreaterThan(0);
  });

  it("学海按场景区分：学业概况 / 重点关注 / 帮扶方案", () => {
    const overview = replyFor("学海", "查看王明鹏的基本学业情况");
    expect(overview.text).toContain("GPA");
    expect(overview.text).toContain("黄色");

    const focus = replyFor("学海", "需要重点关注哪些学业情况？");
    expect(focus.text).toContain("核心课程补修");

    const plan = replyFor("学海", "我该如何开展工作？");
    expect(plan.text).toContain("学业谈话");
  });

  it("鹏程按场景区分：签约 / 岗位推荐 / 简历", () => {
    const sign = replyFor("鹏程", "于伟是否完成就业签约？");
    expect(sign.text).toContain("尚未签约");

    const jobs = replyFor("鹏程", "推荐适合的岗位");
    expect(jobs.text).toContain("自动化工程师");
    expect(jobs.text).toContain("91%");

    const resume = replyFor("鹏程", "帮于伟优化一下简历");
    expect(resume.text).toContain("简历诊断");
  });

  it("回复包含可点击的动作建议（部分场景）", () => {
    const reply = replyFor("鹏程", "推荐岗位");
    expect(reply.actions?.length).toBeGreaterThan(0);
  });
});
