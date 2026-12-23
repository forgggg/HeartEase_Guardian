# 西理长风

西理长风是面向高校辅导员的对话工作台。可以从所带学生名单开始，继续追问同一批学生或某位学生的情况，也可以回顾本次会话。输入框上方提供学生信息、学业、就业、预警和待办五类问题模板。点选后可以编辑，发送时再按当前身份和数据源核验权限。

## 选择运行方式

| 使用场景 | 启动入口 | 数据与权限 |
| --- | --- | --- |
| 本地开发与演示 | `./start.sh` | 默认使用 Mock 身份、模拟学业与就业数据，SQLite 保存会话。无需安装 MySQL 或部署模型。 |
| 远端测试库联调 | `python scripts/run_yiban.py` | 使用独立测试身份实时只读查询 `yiban`，沿用本机 SQLite 会话库。只开放获准学生的基础资料。 |
| 独立 MySQL 应用库验证 | [应用库配置与验收](docs/database/MySQL适配与验收.md) | 用虚构数据验证批次、授权和会话存储。需单独建测试库，不会自动同步远端数据或迁移 SQLite。 |

首次体验请选本地开发。三种模式的公共后端默认都使用 `8000` 端口，切换前先停止原模式。正式校方身份认证与带班清册仍需校方确认。

## 用模拟数据启动

在仓库根目录使用 Python 3.12。以下命令适用于 macOS 和 Linux，已有配置会保留。

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r Backend/xh/requirements.txt -r Backend/moderation/requirements.txt
test -e Backend/changfeng/.env || cp Backend/changfeng/.env.example Backend/changfeng/.env
./start.sh
```

看到“工作台已就绪”后打开 [长风工作台](http://127.0.0.1:8000/)。默认预览页会尝试用模拟账号登录。Windows 可在激活环境、安装依赖并复制[配置示例](Backend/changfeng/.env.example)后运行 `python scripts/run_local.py`，按 Ctrl+C 停止。

启动器依次检查学海（8010）、鹏程（8001）、公共后端（8000）及服务间调用。遇到端口占用时会退出，后台日志保存在 `.run/stack.log`。运行期间可以按需执行以下命令。

```sh
python scripts/run_local.py --check  # 检查三项服务和内部调用
./stop.sh                            # 停止本目录启动器管理的服务
```

默认开发配置使用 `rules-only` 在本机检查输入和输出并遮挡电话、邮箱，不提供模型语义审核。意图模型和回答模型单独配置，示例默认关闭。要测试模型，请先按[三服务与模型配置](Backend/changfeng/README.md)登记允许的模型用途，再执行 `python scripts/run_local.py --check-models`。该检查会向已启用的模型发送合成请求。

## 试一次多轮对话

在同一会话依次发送以下问题。第三句中的姓名请换成第一轮返回的姓名。

1. 我都带哪些学生？
2. 他们的学号呢？
3. 查询【学生姓名】的个人信息。
4. 这位学生读什么专业？
5. 我刚刚都问了哪些问题？

短期记忆用于识别“他们”“这位学生”等指代。会话记忆支持回顾同一账号在当前会话中讨论的主题。追问、查看历史和重新展示资料时都会复核权限。重启公共后端后需重新登录。

## 使用远端只读测试库

仅在获准的本机测试环境使用。按 [yiban 联调与撤权说明](docs/database/yiban实时只读联调.md)配置只读账号、Ollama 审核、意图与回答模型及[模型用途清单](Backend/common/model_policy.example.json)。首次授权需按说明建档，已有授权时直接运行以下命令。

```sh
python scripts/run_yiban.py
```

打开[工作台](http://127.0.0.1:8000/)，手动输入本机 `config/yiban.local.txt` 中的联调口令。可访问[就绪检查](http://127.0.0.1:8000/health/ready)核对数据源、会话存储和传输方式。按 Ctrl+C 停止该进程。

- 每次查询取本机已批准名单与当前带班关系的交集，限一名测试辅导员、最多 20 名学生。默认授权七天，登录有效期一小时。
- 可查姓名、学号、学院、专业和班级。联系方式、成绩、就业、风险筛查及模拟通知暂未开放。远端异常时不会切换到模拟数据。
- 查询在只读事务中执行，默认校验 TLS 证书和主机名。无需在本机部署 MySQL。请勿提交 `.env`、`config/*.local.*`、会话库或包含学生资料的日志。

## 架构与回归

[公共后端](docs/公共后端模块设计文档.md)核验身份和会话归属并审核输入。[意图识别 V2](docs/意图识别模块设计文档.md)结合[会话记忆](docs/会话记忆模块设计文档.md)解析请求，校验规则或模型给出的任务与限定条件，必要时追问。[长风 Harness](Backend/changfeng/harness.py)按授权调用数据服务。候选答复经输出审核后通过 SSE 交付，模型和问题模板均不能授予权限。

从仓库根目录运行以下测试。学海和鹏程各自使用名为 `app` 的包，需分进程运行。涉及 MySQL 的测试需要独立测试实例，配置不足时可能跳过。

```sh
python -m pytest -q Backend/common/tests Backend/changfeng/tests Backend/intent/tests Backend/moderation/tests Backend/fenghuo/tests Backend/database/tests/test_mysql.py Backend/database/tests/test_yiban.py
(cd Backend/xh && python -m pytest -q tests)
(cd Backend/pc && python -m pytest -q tests)
```

进一步阅读 [产品设计](docs/产品设计文档v1.0.md) · [内容安全审核](docs/内容安全审核模块设计文档.md) · [意图 V2 评测](evaluation/intent_v2/README.md) · [开发环境审核与数据库适配验收](docs/开发环境审核与数据库适配验收.md)
