/**
 * 鹏程 · 就业支持 mock 数据（本地 mock 阶段）
 * 依据设计稿 page11-12（于伟 · 岗位匹配 / 简历优化）。
 * 后端 Backend/pc 启动时，历届去向匹配、学生检索与简历诊断会走真实接口，
 * 本文件仅作为后端未启动时的降级数据。
 */

import type { AlumniMatch, ResumeSuggestion } from "../types";

export interface PengchengStudent {
  name: string;
  className: string;
  major: string;
  city: string;
  status: "未签约" | "已签约";
  gpa: string;
  cet: string;
  projects: string;
  internship: string;
  xianJobs: number;
  newJobs7d: number;
  campusJobs: number;
}

export interface Job {
  id: string;
  title: string;
  match: number;
  location: string;
  salary: string;
  requirements: string[];
}

export const pengchengStudent: PengchengStudent = {
  name: "于伟",
  className: "自控 221 班",
  major: "自动化",
  city: "西安",
  status: "未签约",
  gpa: "3.2",
  cet: "英语四级",
  projects: "2 项",
  internship: "1 段",
  xianJobs: 23,
  newJobs7d: 8,
  campusJobs: 16,
};

export const recommendedJobs: Job[] = [
  {
    id: "job_001",
    title: "自动化工程师",
    match: 91,
    location: "西安高新区",
    salary: "8-12K",
    requirements: ["PLC", "自动控制", "Python"],
  },
  {
    id: "job_002",
    title: "PLC 调试工程师",
    match: 87,
    location: "西安经开区",
    salary: "7-9K",
    requirements: ["西门子 PLC", "组态", "现场调试"],
  },
  {
    id: "job_003",
    title: "设备电气工程师",
    match: 82,
    location: "西安高新区",
    salary: "7-9K",
    requirements: ["电气图纸", "变频器", "设备维护"],
  },
];

export const resumeSuggestions: ResumeSuggestion[] = [
  {
    level: "高优先",
    problem: "求职目标不明确",
    suggestion: "明确「自动化工程师 / PLC 调试工程师」为求职目标",
  },
  {
    level: "高优先",
    problem: "项目成果缺少量化",
    suggestion: "补充「完成 3 个控制模块，联动效率提升 20%」等量化描述",
  },
  {
    level: "中优先",
    problem: "岗位关键词不足",
    suggestion: "批量补充 PLC、STEP7、WinCC、Modbus、上位机等关键词",
  },
  {
    level: "中优先",
    problem: "实习职责偏过程",
    suggestion: "突出成果与岗位能力，而非罗列流程",
  },
];

/** 后端未启动时的历届去向匹配降级数据（与 Backend/pc 的 alumni.json 同源） */
export const fallbackMatches: AlumniMatch[] = [
  {
    alumni: {
      id: "201610700001",
      name: "陈志远",
      major: "计算机科学与技术",
      grad_year: "2020",
      city: "西安",
      tags: ["后端开发", "Java", "数据库"],
      destinations: [
        {
          type: "就业",
          organization: "华为技术有限公司",
          position: "Java 后端开发工程师",
          city: "西安",
        },
      ],
    },
    score: 89,
    dimensions: [
      { name: "专业相关", score: 25, weight: 25, evidence: "专业相同" },
      { name: "经历标签重合", score: 26, weight: 30, evidence: "共同标签：后端开发、Java（6/7）" },
      { name: "绩点接近", score: 15, weight: 15, evidence: "绩点 3.57 与 3.58 相差 0.01" },
      { name: "证书重合", score: 8, weight: 15, evidence: "共同证书：软件设计师（中级）" },
      { name: "地域意向", score: 15, weight: 15, evidence: "生源地与去向同属西北" },
    ],
    summary: "陈志远（2020届，就业于华为技术有限公司）与当前学生经历相近",
  },
  {
    alumni: {
      id: "201710700008",
      name: "郑浩然",
      major: "计算机科学与技术",
      grad_year: "2021",
      city: "西安",
      tags: ["升学", "后端开发", "Python"],
      destinations: [
        {
          type: "升学",
          organization: "西安电子科技大学",
          position: "计算机科学与技术（硕士）",
          city: "西安",
        },
      ],
    },
    score: 79,
    dimensions: [
      { name: "专业相关", score: 25, weight: 25, evidence: "专业相同" },
      { name: "经历标签重合", score: 20, weight: 30, evidence: "共同标签：后端开发（4/6）" },
      { name: "绩点接近", score: 9, weight: 15, evidence: "绩点相差 0.25" },
      { name: "证书重合", score: 10, weight: 15, evidence: "共同证书 2 项" },
      { name: "地域意向", score: 15, weight: 15, evidence: "同属西北" },
    ],
    summary: "郑浩然（2021届，升学至西安电子科技大学）与当前学生经历相近",
  },
  {
    alumni: {
      id: "201810700011",
      name: "何子昂",
      major: "计算机科学与技术",
      grad_year: "2022",
      city: "成都",
      tags: ["后端开发", "Java", "金融科技"],
      destinations: [
        {
          type: "就业",
          organization: "招商银行股份有限公司",
          position: "金融科技（Java 开发）",
          city: "成都",
        },
      ],
    },
    score: 73,
    dimensions: [
      { name: "专业相关", score: 25, weight: 25, evidence: "专业相同" },
      { name: "经历标签重合", score: 25, weight: 30, evidence: "共同标签：Java、Spring Boot（5/6）" },
      { name: "绩点接近", score: 15, weight: 15, evidence: "绩点相差 0.13" },
      { name: "证书重合", score: 8, weight: 15, evidence: "共同证书 1 项" },
      { name: "地域意向", score: 0, weight: 15, evidence: "生源地（西北）与去向（西南）不同" },
    ],
    summary: "何子昂（2022届，就业于招商银行）与当前学生经历相近",
  },
];
