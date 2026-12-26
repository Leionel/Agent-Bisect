# Day 5.5 C · 同一条写入，为什么有时能查到，有时丢了？

2026-12-26 在 Windows、Python 3.12.9、SQLite 3.47.1、mcp 1.30.0 上离线实测。新增模型调用 0 次。原项目工作树前后均干净。

**开发者复查入口**　启动 `agentbisect web`，打开专业模式的「因果调试 → 外部实测」。先点「块注释后插入」，再点「WITH 批量插入」。两条原始回执都是 `[]`，只有后一条把数据写进了数据库。展开对应场景可核对写入回执、MCP 回读和独立数据库连接的结果。工作台从[已记录的五轮输出](../src/agentbisect/recordings/ablation.json)复算差异，不启动外部服务。导入的 JSON 只校验内部一致性，无法验证作者与执行环境。

## 1. 从外部工具的承诺选择反例

[上游 MCP Servers](https://gitee.com/mirrors_docker/mcp-servers.git) 的 `src/sqlite`，MIT，版本 0.6.2，提交 `6f7c7f069e7d44991ab205ea3fad221f746d2dd5`。其 `README.md` 第 30–34 行明列 INSERT、UPDATE、DELETE 和受影响行数。Day 5 的 REPLACE 线索超出明列范围。因此在后续工程调查中，人工设计同一条 INSERT 的最小对照。

```sql
INSERT INTO t VALUES (3, 30);
/* batch 7 */ INSERT INTO t VALUES (3, 30);
```

每条语句都在一张新表上执行，初始值是 `(1,10)` 和 `(2,20)`。[SQLite 将注释视为空白](https://www.sqlite.org/lang_comment.html)，[WITH 可用于写入语句](https://www.sqlite.org/lang_with.html)。对非 RETURNING 写入，预期主键、值和受影响行数在[独立断言](../scripts/verify_sqlite_case.py)里逐项列出。回执按该版服务的文本列表格式解析。

[探针](../scripts/sqlite_contract_probe.py)通过 stdio 启动受检副本，用 MCP 客户端初始化、列出工具、调用 `write_query` 与 `read_query`，再用一个新的 SQLite 连接执行排序查询。8 个场景分别检查 3 类观测，任意一项不符即失败。每轮都新建数据库。RunStore 记录的是五个独立进程的退出事件和标准输出。

## 2. 两项改动各自解决了什么

入口在 `src/mcp_server_sqlite/server.py` 第 349–353 行。第 137–157 行先执行 SQL，再按开头的关键字选择提交和回执路径。注释和 WITH 都绕过了该判断。在这个环境中，带注释的插入和删除未持久化。WITH 写入可以持久化，写入回执仍然缺失。

- **A** 根据 `cursor.description is None` 判断该语句没有结果集并进入提交路径。注释用例恢复，但 WITH 批量写入的计数变成了 `-1`。
- **B** 只在 `rowcount < 0` 时用同一连接的 [SQLite changes()](https://www.sqlite.org/c3ref/changes.html) 读取直接影响行数。单改 B 仍进不了回执路径。

| 隔离状态 | 全字段通过 | 仍失败的场景 | 同一回归测试的 CI 结果 |
| --- | ---: | --- | --- |
| 原版 | 3/8 | 注释插入、注释删除、三条 WITH | 拦截，1 |
| 只改 A | 5/8 | WITH 插入两行、更新零行、删除一行 | 未运行 |
| 只改 B | 3/8 | 与原版相同 | 未运行 |
| A + B | 8/8 | 无 | 放行，0 |
| 撤销 A + B | 3/8 | 与原版逐字段相同 | 再拦截，1 |

普通插入、普通更新、删除零行在五轮均通过。原版与撤销版回到临时仓库同一个干净提交 `9989784b`，联合修改的受检提交为 `b5624b9f`。每轮的完整运行编号、源码与探针指纹、耗时和实际输出见[记录](../src/agentbisect/recordings/ablation.json)。每次重建临时仓库都会得到自己的提交号。CI 的放行只覆盖受检业务回归，因果判断来自分开的干预和撤销。

**适用范围**　这两处修改在所测四种组合内都需要。没有验证全局最小性、RETURNING、DDL、并发、触发器或其他 Python / SQLite 版本。上游未改动、未提 PR。该结果是从已有线索出发的工程复验，保留 [Day 5 原始盲测结果和未完成项目](./V09_DAY5_EVALUATION.md)，不回填自主发现成绩。

## 3. 从干净检出复跑

使用上述固定 commit 的 `src/sqlite`，输出目录须在上游仓库外且尚不存在。复跑需要 Git、Python 3.12、AgentBisect、mcp 1.30.0 和 pytest。探针在临时目录运行，核心库不包含针对该项目的匹配规则。

```powershell
python scripts/verify_sqlite_case.py --source ../mcp-servers/src/sqlite --output ../out/receipt-trial
python -I -B scripts/recheck_sqlite_case.py ../out/receipt-trial
```

第一次运行生成隔离 RunStore、`candidate.patch`、历史复现包、持续回归测试、三个 CI Markdown 与 SARIF、`ablation.json` 和可独立分享的 `SQLite-MCP-recheck.zip`。压缩包只包含必要的源码、许可、输出和复验工具。在另一台机器解压后运行 `python -I -B recheck_sqlite_case.py`，依赖 Git、Python 3.12、mcp 和 pytest，无需安装 AgentBisect。

- `history` 携带原始实现，断言复现历史输出。自检预期退出 0。
- `guard` 只携带新探针和正确结果断言。用 `AGENTBISECT_TARGET_REPO` 指定当前项目，缺失即报错。独立复验先核对补丁前后源码指纹，然后对原始、修改、撤销状态运行同一份 guard。两个失败都必须来自输出不符。测试收集失败或环境异常不计作成功拦截。

## 4. 失败轨迹能把调查范围缩到哪一步

在「因果调试 → 追查 Agent」粘贴一条失败记录。`produces` 和 `consumes` 使用同一个标识即可跨过无关步骤。输入标识只用于本地匹配。结果给出至多三个候选、观察到症状的步骤和建议实验。没有可用线索时显示证据不足。候选仍需干预和撤销验证。

```json
{"steps":[
  {"actor":"计算员","content":"导入上期税率","produces":["tax-rate"]},
  {"actor":"排版员","content":"更新页眉"},
  {"actor":"审核员","content":"核对抬头"},
  {"actor":"开票员","content":"执行失败，税率不一致","consumes":["tax-rate"]}
]}
```

[留出清单](./evidence/day5c/selection.json)固定了 [Who&When 数据版本](https://huggingface.co/datasets/Kevin355/Who_and_When/tree/59b9fcba1aaed7bbf206b5f4d3c68b8face2f49c)、样本路径和摘要。以 Day 5 的 10 条为开发样本并排除其路径，另按 `SHA256("ab-5c-holdout-v1/" + 相对路径)` 在两组各取前 20 条。排除规则中记录了预览过的问题编号前缀，这批没有命中。评测前锁定预测器，三种方法只接收相同的问题、步号、参与者和内容。预测使用一步起算，原始标签从零起算。40/40 条有效，跳过 0。弃答按未命中计，新增付费请求 0。

| 方法 | 首选步骤命中（Wilson 95%） | 角色命中 | 前三步候选命中 | 相差至多一步 | 给出候选 |
| --- | --- | ---: | ---: | ---: | ---: |
| 最后一步 | 4/40 [4.0%, 23.1%] | 16/40 | 4/40 | 5/40 | 40/40 |
| 原信号规则 | 6/40 [7.1%, 29.1%] | 12/40 | 9/40 | 14/40 | 40/40 |
| 上游交接候选 | 5/40 [5.5%, 26.1%] | 18/40 | 13/40 | 10/40 | 38/40 |

首选步骤为主指标。相对原规则，新方法独中 5 条，漏掉原规则命中的 6 条。人工构造组由 4/20 降至 1/20，算法生成组由 2/20 升至 4/20。保留原默认方法。前三候选命中和角色命中只作为探索性指标，最后一步基线最多提供一个候选。公开轨迹没有可执行现场，不据此计算恢复率。

[逐条结果](./evidence/day5c/holdout.json)只含路径、步号和统计，不分发轨迹正文。使用固定版本的本地数据集根目录复查，另可在有标签的 JSON 数组或 JSONL 上选用新策略。

```powershell
python scripts/eval_upstream_holdout.py ../dataset --out ../holdout-check.json
python -m agentbisect whowhen-eval labelled.jsonl --strategy upstream --out ../candidates.json
```

## 5. 本轮验收记录

- 从两个独立输出目录完成整套实验，共 10 个不同运行编号。两次的逐场景观测、源码指纹、输入和回归测试指纹一致。两个压缩包均通过文件校验。首轮压缩包解压后，在未安装 AgentBisect 的独立环境实跑得到 0、1、0、1。
- 两批相关 Python 回归合计 65/65 通过，Node 测试 12/12 通过，均无跳过。没有执行全仓 Python 回归。临时源码副本构建的 0.7.0 wheel 在空环境中可以读取五轮记录并运行新增 CLI 策略。本轮没有改动发布版本。
- 本地浏览器检查了实测矩阵、两种写入差异、运行编号、空输入错误、恢复示例、四步自填轨迹与原有分叉演练。留出集离线复跑两次，除耗时外结果一致。未进行线上部署或模型调用。
