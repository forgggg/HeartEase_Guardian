# 西理长风协作指南

本文件适用于整个仓库。产品的主要用户是高校辅导员。开发、测试与汇报默认使用中文，界面文案直接说明用户能做什么、当前结果和下一步。

## 开始工作

- 先看 `git status --short`，区分已有改动和本次任务。基于现有文件增量修改，保留未提交的工作和历史评测结果。
- 从 `docs/产品设计文档v1.0.md` 和相关模块的设计文档确认目标，再对照代码、配置示例与测试核实现状。设计目标、Mock 联调能力、生产能力要分开说明。
- 用户明确要求先讨论或等待开始指令时，只做约定范围内的分析。提交、推送、合并和修改共享环境按当次授权执行。

## 代码入口

| 任务 | 优先查看 |
| --- | --- |
| 登录、会话、权限、历史、SSE、模型数据去向 | `Backend/common/` 下的 `main.py`、`identity.py`、`workflow.py`、`history.py`、`model_policy.py` |
| 输入与输出审核 | `Backend/moderation/`、`docs/内容安全审核模块设计文档.md` |
| 中文问句、意图、追问及模型兜底 | `Backend/campus_queries.py`、`Backend/intent/`、`docs/意图识别模块设计文档.md` |
| 长风任务分派、授权取数、答复 | `Backend/changfeng/turn.py`、`harness.py`、`profile.py` 和同目录 README |
| 学海、鹏程、烽火、问典 | `Backend/xh/`、`Backend/pc/`、`Backend/fenghuo/`、`Backend/wendian/` |
| 工作台与交互 | `Frontend/changfeng.html` |
| 模拟数据、评测及图表 | `data/mock/`、`evaluation/`、`scripts/` |

## 处理提问与数据

1. 按登录身份核验会话归属，执行输入审核，通过后再识别意图、分派任务、授权取数。候选回答经输出审核后发布。审核、意图、数据权限分别作出判断。
2. 明确问法由规则处理。规则不能可靠判断时，用已配置的意图模型分析审核通过的原文或未识别分句。校验模型返回的任务、原文依据和依赖。仍不明确时提出具体的澄清问题。不要把测试题、学生姓名或固定答案硬编码为业务逻辑。
3. 采用“辅导员主角色 + 数据范围 + 附加操作权限”。公共后端与数据服务分别核验，取两者允许的交集。模型输出、模板、前端参数和用户自述都不能授予权限。名单、单人画像、联系方式、风险筛查分别按需取字段。
4. 输入与输出各审核一次，保留原文中的限定条件。有效判定中，安全与存疑放行，明确风险拦截。审核异常时停止本轮。模型请求遵循 `Backend/common/model_policy.py` 和用途清单。电话、邮箱等按策略脱敏，交付时才拼接的字段不得写入模型上下文、聊天正文或日志。
5. 历史、重放、追问和流式交付都要重新核验权限。区分无权限、查无数据、服务异常和需要补充信息。数据源失效时不得换用范围更大的数据源。使用虚构样例，勿提交密钥、真实学生资料、联调数据库或含敏感内容的日志。
6. 聊天页用一句话随真实阶段更新进度。保留已审核的用户消息，核对流式增量与最终结果一致。涉及接口或能力变化时，同步相关文档与回归用例。

## 本地运行与验证

建议使用隔离的 Python 3.12 环境。按根目录 `requirements.txt`、`Backend/xh/requirements.txt` 和 `Backend/moderation/requirements.txt` 安装任务需要的依赖。启动前查看 `Backend/changfeng/README.md` 与各服务的配置示例。不要打印或覆盖已有的 `.env`。使用 Mock 身份和模拟数据，先检查端口与已运行的进程。

以下命令从仓库根目录分别运行。学海、鹏程需要独立的工作目录，公共后端按已启用的服务配置内部凭据和辅导员映射。

```sh
(cd Backend/xh && python -m uvicorn app.main:app --host 127.0.0.1 --port 8010 --no-access-log)
(cd Backend/pc && python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-access-log)
python -m uvicorn Backend.common.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

先跑受影响的测试，再按改动范围回归。两个独立服务都使用 `app` 包名，测试需分进程运行。

```sh
python -m pytest -q Backend/common/tests Backend/changfeng/tests Backend/intent/tests Backend/moderation/tests Backend/fenghuo/tests
(cd Backend/pc && python -m pytest -q tests)
(cd Backend/xh && python -m pytest -q tests)
git diff --check
```

- 对聊天问题复现用户原句，补充未见过的说法、上下文切换、无数据、越权、撤权、模型异常等用例。检查真实路由、接口返回和页面显示，避免只验证文案。
- 需要评测时保留 V1 基线和独立保留集，固定测试口径，注明样本数、运行环境、模型、失败及未判定数量。汇报中区分离线测试、真实模型联调和实测延迟，标出未验证的部分。
