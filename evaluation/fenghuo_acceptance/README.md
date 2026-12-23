# 烽火专项验收

在项目根目录运行。使用与后端相同的 Python 环境，安装学海与公共后端的测试依赖。只读联调需要已运行的本地学海、当前样例数据、辅导员映射和校园 Ollama。输入审核对照使用相同配置。请勿连接真实学生信息或生产服务。

```sh
export PYTHONPATH="$PWD:$PWD/Backend/xh${PYTHONPATH:+:$PYTHONPATH}"
export FENGHUO_RUN="fenghuo-$(date +%Y%m%d-%H%M%S)"
for step in cases risk verify_batch access live verify_input results
do
  python -m "evaluation.fenghuo_acceptance.$step" || break
done
```

结果写入 evaluation/var 下的独立目录。保留原始观测，脚本拒绝覆盖已有样例及原始记录。results 可对同一目录重新汇总。figure 为首轮基线专用，使用 Pillow 和苹方字体。只有新轮次与基线的图注条件一致时才能复用此图。

- cases 在执行前按模块设计 4.2、4.3 手工定义场景和预期，独立于被测代码。每个模板有四种参数组合。执行 risk 时从原始模拟课程记录走学海指标和规则投影，使用问典联调培养方案，组合研判复用前两项分支，另测百人批筛。verify_batch 按学期重查全部有制度依据的学期样例，与个案共用标签，不重复计入准确率。
- access 使用临时身份、临时 SQLite 和 FastAPI 测试客户端。预期拒绝与授权放行都要符合断言。故障注入只在临时审计库中拒绝 INSERT。生产环境仅检查开发入口关闭。
- live 独立启动聊天服务，先预热，再用三份开发身份映射同一授权范围。每次使用新会话。12 题各测五次，单路和三路分别测量，顺序按固定种子打乱。按原始 SSE 首个正文增量与结束事件计时。只核对关键证据、流式拼接与最终正文的一致性。verify_input 单测输入审核，不计入聊天样本。
- results 按中风险及以上需关注统计误报和漏报。低风险是负例，等级未知单列。被测结果若无法定级，不计为正确。高风险单独统计低估。P95 使用向上取整的最近秩。记录单位为毫秒。

所有结果只描述当前模拟数据和既定规则的相符程度。题型有关联，不能据此推断真实学生的未来风险、校级并发容量或生产环境合规性。

## 与首轮基线对比

在完整复测成功后，保持新的 FENGHUO_RUN 目录设置不变，运行以下两条命令。需要保留同级 fenghuo-01 目录。

```sh
python -m evaluation.fenghuo_acceptance.compare
python -m evaluation.fenghuo_acceptance.comparison_figures
```

比较时先核对场景、标签、权限检查、问法、题号、并发分组及重复顺序。回复结束时间只比较同一题、同一轮、同一负载下两次均命中关键证据的记录。所有请求的状态和未匹配的情况另载于 comparison.json。V1 及第一轮优化的图注仅适用于本轮固定样本。
