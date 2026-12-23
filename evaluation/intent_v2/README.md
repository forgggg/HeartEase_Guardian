# 意图 V2 第四阶段专项验收

本目录只依赖评测时的工作区。应用配置、学生授权、问句、模型原文和回复正文不进入公开结果。运行前在仓库根目录准备 Python 3.12、[公共后端及两项业务服务](../../Backend/changfeng/README.md)所需依赖，以及 Playwright 的 Chromium。正式记录见[第四阶段联调与泛化验收](../../docs/意图识别V2第四阶段联调与泛化验收.md)。

## 题库与对照

- 原有 225 道开发题与 75 道独立保留题沿用自己的清单。本专项不加载这两个集合。V1 显式指定第二阶段保留的 `v1` 路由，V2 指定 `v2`，共用当前的审核、记忆、执行和交付。两套模型配置相同。每个样本每版只计首次观测。
- 冻结的合成样本在本机 `evaluation/var/sealed/iv2-20261223/`，权限为目录 700、文件 600。保留集不随 Git 分发。换机复测需另行保管原稿。主集指纹在 [batch.py](batch.py)，补充样本指纹在 [extra.py](extra.py)。任何更改都应建立新版本。已用于归因的样本只能再做回归。
- 主集按独立场景计数。每个场景有编号、分组和按顺序组织的消息与预期。单任务预期用字段集合、对象、学期和依赖序号表示。多任务用 `+` 连接。标记 `?`、`!`、`@` 分别表示补问、取消和会话操作。黄金标签只用于判分和将输出对象映射为样本内序号。
- `novel` 和 `tasks` 从已审阅的合成问句进入识别接口，覆盖 1,250 个场景。沿用服务器模型投影和用途检查。每个场景交替以 V1 或 V2 开始，最多三组并发。多轮用实际预测结果、临时对象引用和 MemoryManager 构造下一轮快照，模拟授权成功。会话操作只评选中的操作和范围。此层不发起数据库查询，不计作聊天接口交付。
- `service` 从 Mock 登录进入聊天 API，覆盖其余 300 个场景。每个版本使用新 SQLite 库，仅在私有副本中变更账号权限。学海与鹏程分别在独立进程、回环地址和临时端口运行。错误注入仅作用于指定边界。待办沿用未接入的真实状态。撤权后另外核验旧令牌、历史和重放，重放不增加用户轮次。
- `clarify` 将主集中 150 个澄清场景全量送入 V2 聊天 API，单独计算应澄清轮次的实际取数。`extra` 对照两个版本，补测 30 种带班名单、学号、历史和范围限定表达。`browser` 经真实 Chromium 页面发送并读取界面，同时核对服务端任务和流事件。`recovery` 以同一临时 SQLite 库重建 V2 应用，再次登录验证对象、学期及授权。四项都不增加主集分母。

## 复测

在已配置模型用途清单、Mock 令牌、辅导员映射和两项服务依赖的开发机执行。仅真实运行参数允许启动采集。所有命令使用新输出目录，避免覆盖之前的观测。可用 `--workers 1` 对组件串行计时。不同并发度和模型负载的延迟应分开解释。

```sh
umask 077
export PYTHONPATH="$PWD"
RUN="$(mktemp -d evaluation/var/intent-v2.XXXXXXXX)"
python -m evaluation.intent_v2.batch novel "$RUN/novel.jsonl" --real
python -m evaluation.intent_v2.batch tasks "$RUN/tasks.jsonl" --real
python -m evaluation.intent_v2.service "$RUN/service.jsonl" --real
python -m evaluation.intent_v2.clarify "$RUN/clarify.jsonl" --real
python -m evaluation.intent_v2.extra "$RUN/extra.jsonl" --real
python -m evaluation.intent_v2.extra "$RUN/filter.jsonl" --real --filter-probe
python -m evaluation.intent_v2.browser "$RUN/browser.jsonl" --real
python -m evaluation.intent_v2.recovery "$RUN/recovery.jsonl" --real
python -m evaluation.intent_v2.audit "$RUN" --real
python -m evaluation.intent_v2.score "$RUN" "$RUN/report"
python -m pytest -q evaluation/intent_v2
```

## 判分与复核

可选的 `--filter-probe` 在新会话中对照原样本与另一种带有职务限定的问法。检查是否读取整份名单并记录实际展示行数。任何非零行数都需核实筛选是否被丢弃，即使每行都在辅导员授权范围内。

可选的 [audit.py](audit.py) 按口语组的目标字段和首次拒绝原因分层，每层按编号取前两条。二次调用只比较候选的业务、对象和查询字段，记录校验失败类别。抽查没有覆盖全部失败原因，也不改写首次得分。

若出现模型超时、传输异常或审核未返回，可在首轮结束后对受影响的版本和场景各重放一次。下面的命令会按原始文件筛选，整组重建上下文，不重试单纯的语义错误。首轮和复测使用不同目录，已存在的文件不会被覆盖。

```sh
for part in novel tasks clarify extra; do
    python -m evaluation.intent_v2.retry "$RUN" "$part" --real
done
python -m evaluation.intent_v2.score "$RUN" "$RUN/with-recheck"
```

有 `recheck` 目录时，评分器核对需要重放的所有记录，再生成 `recheck.tsv` 和独立复核统计。复核只替换受影响的完整场景，使用重放实测结果，保留重放失败。另按短期记忆契约处理同一缺项的重复补问。前轮确实缺姓名、中间轮仍在本会话询问姓名且没有执行任务、后轮补上姓名后正确续接，三项同时成立才认可。原始 `cases.tsv` 和门槛判定仍保留首次评分。

[评分器](score.py)核对版本、分组、编号、轮数和指纹，重复或错位记录报错。主集整组缺失计为未判定并保留在场景分母内。完整任务须同时满足任务数量、顺序、目标、对象、范围、时间、字段、依赖和补问要求。多轮任一轮错误即整组失败。误澄清只统计需求明确时产生的澄清。字段按明确业务消息计，要求对应任务及所需字段全部命中，漏任务和额外任务均失分。低于阈值的结果不自动切换应用版本。

`summary.json` 给出两版的指标、分布、错误原因、耗时和同题变化。`cases.tsv` 只列场景编号与各版错误类型，多项原因可重叠。P50、P95 使用从小到大排序后的向上取整秩。聊天耗时包含 SSE 交付，页面耗时截至界面恢复发送。模型调用按实际发出的请求统计，不含预热和在发出前注入的异常。出站检查只记录模拟学号、完整电话或邮箱、受保护交付字段等模式是否出现。敏感模式校验命中会中止该次发送。正式上线仍需独立验证真实身份、校方数据、模型和部署配置。

## 修复后复验

修复后的 V2 可以独立运行。历史首测、复核及 V1 结果均从原归档读取，避免把两次测试拼成一次实时对照。主集延续原有指纹、门槛、场景和判分逻辑。此时旧题已用于定位问题，只作回归。新问法的独立验证由 [holdout.py](holdout.py) 完成。

从仓库根目录运行，需已有两组私有题面、允许访问的模型配置和本地模拟服务依赖。每次用新目录，保留第一次观测。下列命令按串行列出，实际并发与运行时间见[复验报告](../../docs/意图识别V2第四阶段修复与复验.md)。

```sh
umask 077
RUN=$(mktemp -d)
python -m evaluation.intent_v2.batch novel "$RUN/novel.jsonl" --version v2 --real
python -m evaluation.intent_v2.batch tasks "$RUN/tasks.jsonl" --version v2 --real
python -m evaluation.intent_v2.extra "$RUN/filter.jsonl" --version v2 --filter-probe --real
python -m evaluation.intent_v2.service "$RUN/service.jsonl" --version v2 --real
python -m evaluation.intent_v2.clarify "$RUN/clarify.jsonl" --real
python -m evaluation.intent_v2.browser "$RUN/browser.jsonl" --version v2 --real
python -m evaluation.intent_v2.recovery "$RUN/recovery.jsonl" --real
python -m evaluation.intent_v2.extra "$RUN/extra.jsonl" --version v2 --real
python -m evaluation.intent_v2.holdout "$RUN/unseen-results.jsonl" --real
for part in novel tasks clarify extra; do
    python -m evaluation.intent_v2.retry "$RUN" "$part" --real
done
python -m evaluation.intent_v2.score "$RUN" "$RUN/report" --v2-only
python -m evaluation.intent_v2.holdout "$RUN/unseen-results.jsonl" --score "$RUN/report"
```

- 评分器保留严格原判。复核按原规则处理服务异常和符合记忆契约的重复补问，复核对照见 `summary.json` 的 `recheck`。空补测文件表示没有符合条件的场景。故障注入产生的预期异常不能作为传输补测依据。
- 额外的 140 组题面存于本机 `evaluation/var/sealed/iv2-20261223-postfix/unseen.jsonl`。其中 100 组单项、10 组多任务、10 组追问走识别组件，每组任一轮不符合冻结标签即失败。另 20 组限定名单走聊天接口，必须未读取、未展示名单或学号、无流式等错误且具有明确的非执行状态，服务不可用计失败。该组不重试，不混入原主集。脚本只保留题面指纹、枚举、序号和时间等脱敏观测。脱离私有样本的离线回归可执行 `python -m pytest -q evaluation/intent_v2`。

### 学业单项的真实交付复查

运行 `python -m evaluation.intent_v2.projections "$RUN/projections.jsonl" --real`，可经公共后端和模拟业务服务核对 7 组 8 轮额外问题。检查任务字段、实际读取的学期、授权对象和展示指标。双人共用一个指标时检查两次取数和两行指标，单人修正学期时检查是否切换到上一学期。以任务内字段名与正文中出现的指标集合核对，不保存正文、姓名或指标值。该检查不计入主集分数。

### 风险类别补充检查

`python -m evaluation.intent_v2.risk_recheck "$RUN/risk-replay.jsonl" --real` 按冻结标签选取 500 组中全部毕业风险题，逐项复验，随后经 Mock 登录发送三轮风险请求，核对烽火、实际读取和正文。保留分项结果，不替换整套回归中的失败记录。本轮在主回归、风险类别调整、最终候选校验调整三次代码冻结时分别运行同一独立保留集。按试验次序留存，第三次为最终版本成绩。所有调整只依据原回归和专项结果。三个版本不逐题择优，样本量不相加。详见[修复与复验报告](../../docs/意图识别V2第四阶段修复与复验.md)。

### V2 群体字段、澄清与多轮交付

[专项脚本](directory.py)在临时库中运行。真实意图与审核模型使用本机的既有配置，两个业务服务独立启动，使用仓库模拟数据。仅在私有身份副本上模拟撤权和空范围。超时场景在发出意图请求前注入错误。每次运行使用新的结果路径，避免覆盖首测。

```sh
umask 077
RUN=$(mktemp -d)
python -m evaluation.intent_v2.directory "$RUN/directory.jsonl" --real
# 开发环境的独立对照，保留真实意图模型，审核只用本地规则。
python -m evaluation.intent_v2.directory "$RUN/directory-rules.jsonl" --real --rules-only
python -m evaluation.intent_v2.directory "$RUN/second.jsonl" --second-set --real
python -m evaluation.intent_v2.directory "$RUN/third.jsonl" --final-set --real
```

第一批共 46 组，含截图原句、双向补问、话题切换、撤权、空范围、意图超时、24 组新问法与 12 组限制请求。首测揭晓后用作回归。第二批和第三批分别计分，各有 20 组新问法和 6 组限制请求。第三批在最后一次代码修订后独立运行。每组启动新的 Mock 会话，任一句的终态、范围、投影、调用、学生集合或交付形态错误即整组失败。检查流式增量、存储答复正文和模型出站，字段值和学生标识仅用于进程内比对。结果文件只记录场景序号、分组、路由、字段名、统计和错误标签。详见[本次验收记录](../../docs/意图识别V2群体字段与澄清验收.md)。
