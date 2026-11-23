/**
 * 学海 · 学业帮扶 mock 数据（本地 mock 阶段；后端 Backend/xh 尚未接入）
 * 依据设计稿 page07-09（王明鹏学业画像）。
 */

export interface FailedCourse {
  name: string;
  type: "核心必修" | "专业选修" | "公共必修";
  status: "未通过" | "成绩偏低";
}

export interface KeyPoint {
  title: string;
  detail: string;
  priority: "高优先" | "持续关注";
  tags: string[];
}

export interface HelpTask {
  title: string;
  deadline: string;
  detail: string;
  basis: string;
}

export interface XuehaiStudent {
  id: string;
  name: string;
  className: string;
  college: string;
  gpa: number;
  gpaDelta: number;
  creditsGot: number;
  creditsTotal: number;
  failedCourses: FailedCourse[];
  absentWeeks: number;
  absentCount: number;
  homeworkRate: number;
  warnLevel: "绿色" | "黄色" | "橙色" | "红色";
  keyPoints: KeyPoint[];
  taskList: HelpTask[];
  courseImpact: string;
}

export const xuehaiStudent: XuehaiStudent = {
  id: "2023****1042",
  name: "王明鹏",
  className: "水利水电工程 2302 班",
  college: "水利水电学院",
  gpa: 2.42,
  gpaDelta: -0.31,
  creditsGot: 112,
  creditsTotal: 164,
  failedCourses: [
    { name: "水工结构力学", type: "核心必修", status: "未通过" },
    { name: "工程水文学", type: "核心必修", status: "未通过" },
    { name: "水利工程施工", type: "专业选修", status: "成绩偏低" },
  ],
  absentWeeks: 8,
  absentCount: 4,
  homeworkRate: 78,
  warnLevel: "黄色",
  keyPoints: [
    {
      title: "核心课程补修",
      detail: "水工结构力学、工程水文学未通过，影响后续专业课程与毕业要求。",
      priority: "高优先",
      tags: ["课程关系", "补修条件"],
    },
    {
      title: "学习行为核实",
      detail: "近 8 周缺勤 4 次、作业按时率 78%，需先确认缺勤与未交作业原因。",
      priority: "高优先",
      tags: ["查看考勤", "查看培养计划"],
    },
    {
      title: "学分进度跟踪",
      detail: "已获 112/164 学分，缺口 52 学分，需对照培养计划逐学期补齐。",
      priority: "持续关注",
      tags: ["成绩单", "培养计划"],
    },
  ],
  taskList: [
    {
      title: "学业谈话：核实缺勤、未交作业与课程困难",
      deadline: "建议 2 日内完成",
      detail: "先核实缺勤和学习困难，再与学生共同确认补修安排。",
      basis: "成绩单 · 近 8 周考勤",
    },
    {
      title: "确认补修安排",
      deadline: "建议本周五完成",
      detail: "课程：水工结构力学、工程水文学。",
      basis: "培养计划 · 课程先修关系",
    },
    {
      title: "建立两周跟进",
      deadline: "持续跟踪",
      detail: "每周核对考勤与作业提交情况。",
      basis: "课程关系 · 补修条件",
    },
  ],
  courseImpact:
    "若本学期未完成补修，将影响后续课程与毕业要求达成。",
};
