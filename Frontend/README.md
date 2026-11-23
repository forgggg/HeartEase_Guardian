# 西理长风 · 学工超级智能体辅导员工作台（前端）

React + TypeScript + Vite 实现的长风 / 学海 / 鹏程三个页面，界面按《易心守护-图片集.pdf》
设计稿 page04（长风）、page07-09（学海）、page11-12（鹏程）还原：深藏青 `#06153e` 侧栏 +
主蓝 `#0251b0` 强调 + 白底信息卡。

## 核心规则：长风的总对话路由

**长风只是一个总对话页面**。根据对话内容判定流向（`src/lib/intent.ts`）：

| 对话内容 | 判定 | 流转 |
| --- | --- | --- |
| 命中就业类关键词（就业/签约/岗位/简历/offer/往届/薪资…） | 鹏程 · 就业支持 | `/pengcheng` |
| 命中学业类关键词（成绩/绩点/GPA/挂科/学分/考勤/补修…） | 学海 · 学业帮扶 | `/xuehai` |
| 未命中 / 两类平分 | 留在长风 | 长风给出引导话术 |

流转时聊天流中会显示「意图识别：命中 XX 关键词 → 已流转至 XX」的提示卡，并把原问题
带入目标页面自动追问。注意：「工作」这类宽泛词**不**作为就业关键词，避免把
“今天有哪些重点工作”误判为就业场景（有单测覆盖）。

## 页面结构

- `/`（长风）：智能问答 + 右侧「重点预警 / 待办统管 / 能力矩阵（六大智能体入口）」
- `/xuehai`（学海）：学业画像（GPA/学分/挂科/缺勤/预警等级）+ 未通过课程表 + 重点关注事项 + 帮扶任务清单
- `/pengcheng`（鹏程）：就业画像 + 推荐岗位（匹配度排序）+ 历届去向匹配 + 简历优化（上传诊断）

## 运行

```powershell
cd Frontend

# 1. 安装依赖（首次；用机器自带的 npm 即可，无需安装 pnpm）
npm install

# 2. 启动前端开发服务器（http://localhost:5173）
npm run dev

# 3.（可选）启动鹏程后端，前端 /api 会代理到它；不启动则自动降级 mock
cd ..\Backend\pc
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000

# 单元测试（意图路由 7 例 + 回复生成 4 例）
npm run test

# 生产构建（tsc 类型检查 + vite 打包到 dist/）
npm run build
```

> 浏览器请访问 **http://localhost:5173**（vite 默认绑定 localhost；用 127.0.0.1 可能连不上）。

### 常见安装问题

- **`pnpm: 无法将"pnpm"项识别…`**：不需要 pnpm，本项目直接用 `npm install`。
- **`npm error Log files were not written … E:\node\node_cache\_logs`**：本机 npm 缓存目录不可写，
  执行一次 `npm config set cache "%USERPROFILE%\.npm-cache"` 即可（已在本机配置）。
- **首次安装提示 `esbuild` 脚本未批准**：执行 `npm approve-scripts esbuild` 后再
  `npm install`（本机已批准并写入 package.json 的 `allowScripts`）。

## 与后端的关系

- `vite.config.ts` 把 `/api` 代理到 `http://127.0.0.1:8000`（去掉 `/api` 前缀）。
- 已接真实接口：`GET /students`、`GET /alumni/match/{student_id}`、`POST /resume/revise`（简历诊断）。
- 后端未启动时，`src/lib/api.ts` 自动降级为 `src/data/pengcheng.ts` 的本地 mock，
  页面右上会标注「真实接口 / mock 降级」，演示不受影响。
- 学海目前纯本地 mock（`src/data/xuehai.ts`），等 Backend/xh 就绪后按同样方式接入。
- 对话回复（`src/lib/chat.ts`）为本地流式模拟，接入 LLM 时只替换该文件。

## 目录

```
src/
  App.tsx                    路由：/ /xuehai /pengcheng
  main.tsx                   入口
  styles/global.css          设计稿主题样式
  types.ts                   共享类型
  lib/intent.ts              长风意图识别与路由（核心规则）+ intent.test.ts
  lib/chat.ts                对话回复生成 + chat.test.ts
  lib/useChat.ts             流式聊天 hook
  lib/api.ts                 后端客户端（自动降级 mock）
  data/xuehai.ts             学海 mock（王明鹏学业画像）
  data/pengcheng.ts          鹏程 mock（于伟岗位/简历）
  components/                Sidebar / TopBar / ChatPanel / 三页右栏面板
  pages/                     ChangfengPage / XuehaiPage / PengchengPage
```

## 注意事项

- 包管理器统一用 **npm**（`package-lock.json`）。如果团队里有人用 pnpm，请先删除
  `node_modules` 再切换，不要混用——两种布局不兼容，混用会导致安装报错。
