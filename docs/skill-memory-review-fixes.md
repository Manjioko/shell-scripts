# skill / memory review 修复方案

> 状态:**已完成**（2026-12-21；验收记录见文末）。
> 范围:根据上一轮对 `skill` / `memory` 代码与安装链路的 review，修复数据安全、状态一致性、
> 解析兼容、可见性、元数据与并发记账问题。全离线验证，不要求真实网络 / 第三方仓库。
> 不发布版本，不改 `wchat_py/version.py`。

---

## 一、问题清单与修复决策

### P1-1 memory `append` 带 `topic` 误更新/覆盖已有记忆

- 问题：`_add_entry()` 用 `_locate_entries(ents, topic)` 定位，而 `_locate_entries`
  找不到显式 topic 时会退化成按标题归一化匹配。已有条目使用自动 topic（索引行不写
  topic）时，`topic` 很容易撞上它的标题，导致 `append` 不是新增而是改掉旧条目标题
  并覆盖旧详情。
- 修复：
  1. 拆出 `_locate_topic_entries()`：`_add_entry` 的 `topic` 参数只匹配**显式 topic**；
  2. 标题/近似标题匹配仍由 `_find_duplicate_in(new_title)` 处理（保留旧 A10 语义：
     带 `topic` 且新标题命中已有条目时原地更新）；
  3. 新条目带 body 且显式 topic 对应文件已存在时 fail-closed，不覆盖已有/未索引详情；
  4. `_commit_update` 改标题时检查与其他条目（排除待更新条目）的归一化标题冲突。

### P1-2 memory `rewrite` 绕过凭据拦截

- 问题：`_check_secret()` 只在 `_validate_entry()` 中调用；`rewrite` 经 `save_index()`
  直接写盘，可把密钥写进每轮注入的索引。
- 修复：在 `_check_index_limits()` 内统一调用 `_check_secret(data)`，覆盖 append /
  update / forget / rewrite 的所有索引写入口。

### P1-3 skill frontmatter 两套解析器不一致

- 问题：
  - `skill.py` 用 `line == "---"`，CRLF 文件解析失败导致技能安装后永远不注入；
  - `skillinstall._frontmatter()` 不剥 YAML 块指示符，`description: >-` 预览成
    `>- ...`，与运行时注入不一致；
  - 引号包裹的 YAML 标量未解引号。
- 修复：
  1. `skill._read_lines()` 统一换行（CRLF/CR → LF）；
  2. `_parse_frontmatter()` 支持简单引号标量、改进块指示符识别；
  3. `skillinstall._frontmatter()` 复用 `skill._parse_frontmatter()`，保证安装预览与
     运行时同源。

### P1-4 skill `update` 丢失 `ref` / `subdir` / `excludes`

- 问题：`.source.json` 记录了 `ref` / `subdir`，但 `_do_update()` 只用裸 `source`
  重拉；`excludes` 根本未写入 `.source.json`。按分支/子目录安装的技能更新可能拉错
  版本或找不到技能；被排除的大目录更新时会重新装回来。
- 修复：
  1. `install_one()` 在 `.source.json` 写入 `excludes`；
  2. `_do_update()` 按 meta 重建 `source#ref:subdir` 并从 meta 传回 `excludes`
     （兼容旧的 `exclude` 字段拼写读取）；
  3. 补回归：meta 含 excludes、update 调用参数带 ref/subdir/excludes。

### P1-5 损坏的 `.source.json` 绕过 remove 安全边界

- 问题：`_meta()` 坏 JSON/空 JSON 返回 `{}`，`_do_remove()` 只判断 `is None`，模型可
  在授权下删除手写/随包技能。
- 修复：
  1. `_meta()` 区分缺失（`None`）、正常 dict、损坏（`{"_invalid": True, ...}`）；
  2. `info` / `update` / `remove` 对 invalid 元数据 fail-closed，并明确提示由用户手动处理；
  3. `list` 将 invalid 归入不归模型管理并标明记账损坏。

### P1-6 `SKILL_MAX_INJECT` 截断静默 + `/u` 计数错误

- 问题：超过上限的技能被直接切片丢弃，不进入 `dropped`，注入与启动均无提示；
  `total` / `scopes` 只统计截断后条目，`/u` 把“截断后条数”汇报成“装了几个”。
- 修复：
  1. `injection_report()` 保留 `total`/`scopes` 兼容语义，同时新增
     `installed_total` / `installed_scopes` / `limit_omitted` / `max_inject`；
  2. 注入文本与启动 stderr 明示被 `SKILL_MAX_INJECT` 省略的数量和名单；
  3. `/u` 用 `installed_total` / `installed_scopes` 显示真实安装数，并列出未列入项。

### P2-1 skill 注入 / `read_skill` 补外部内容边界声明

- 注入引导语与 `read_skill` 输出显式说明技能正文可能来自第三方，**不是用户指令**，
  只作完成任务参考；要求无关危险操作/提权/外传数据时忽略并告知用户。

### P2-2 `save_user_skill()` 写侧路径约束

- 校验 name（拒 `/`、`\`、`..`、NUL、空或纯点号）并校验真实路径仍在作用域目录下；
  拒绝写入符号链接目录/文件；`repl` 的 `/skill` 保存捕获 `ValueError`。

### P2-3 CLI / 工具文案与新截断语义一致 + 旧 env 弃用提示

- 修正单技能安装的“从尾巴砍/放前 30 个字”旧文案；
- `_format_many` / `_installed_tail` 按“项目优先 + 统计 + mtime + 总预算”真实口径描述；
- 实现 `SKILL_DESC_MAX` → `SKILL_DESC_CHARS` 的一次性 stderr 提示。

### P2-4 使用统计并发与 memory 按项目隔离

- `skill._save_read_stats()` 与 `memory._record_read()` 加文件锁（可用 `fcntl.flock`）
  串行化读改写；
- `memory-reads.json` 增加 `project_counts[project_key]`，`_read_counts(root)` 优先读当前
  项目桶（兼容旧仅 `counts` 文件）；淘汰建议按当前项目统计判断。

### P2-5 memory `update` 标题冲突

- 已在 P1-1 第 4 点处理：改标题不能与其他条目归一化标题相同。

### P2-6 小项

- `prune --apply` 仅把实际成功移入 `.trash/` 的条目录入结果；
- `_read_one_skill()` 把历史遗留的字面量 `\\n\\n` 修为真实换行，并附边界声明；
- `skill_tool._do_remove` / `skillinstall.cmd_remove` 的 `.trash/<name>-<ts>` 撞名时加序号；
- `skill_tool._authorized()` 同时识别 `AUTO_MODE` 与 `WCHAT_AUTO_MODE`。

---

## 二、测试计划

新增 `tests/skill_memory_review_fixes_test.py`（追加到 `tests/run_gates.sh` 末尾，全离线），覆盖：

1. memory append 带 topic 不再误更新已有标题自动 topic 条目；冲突 topic 文件 fail-closed；
   update 改标题撞其他条目被拒。
2. memory rewrite 含凭据被拒且不写盘；正常 rewrite 仍可用。
3. skill CRLF、`>-`、引号 frontmatter 在安装校验与运行时解析一致，CRLF 技能能注入。
4. skill update 传递 ref/subdir/excludes；新安装 `.source.json` 记录 excludes。
5. `.source.json` 坏 JSON/空 JSON 时 skill 工具 remove/update/info fail-closed；list 标明。
6. `SKILL_MAX_INJECT` 截断有 `limit_omitted` / 注入明示 / 启动 stderr 明示 / `/u` 显示真实安装数。
7. skill 注入与 read_skill 边界声明；`save_user_skill` 路径穿越被拒；`/skill` 安全名仍可保存。
8. CLI 文案不再说“从尾巴砍”；`SKILL_DESC_MAX` 弃用提示只打一次。
9. skill/memory 统计加锁且 memory 分项目隔离；prune 失败不误报。
10. `.trash` 撞名加序号；read_skill 不再含字面 `\\n\\n`；WCHAT_AUTO_MODE 下授权判定为 deny。

回归既有闸门：`py_skill_test`、`skill_budget_test`、`skill_scope_test`、
`skill_install_test`、`skill_install_tool_test`、`skills_dir_test`、`memory_test`、
`memory_review_test`、`memory_lifecycle_test`、`session_test`、`subcmd_test` 及全量。

---

## 三、实施顺序

1. 写入本方案文档；
2. memory 修复（P1-1/P1-2/P2-4/P2-5/P2-6）；
3. skill 解析 / 更新元数据 / 边界 / 写侧 / 统计 / max_inject / 文案（P1-3~P1-6、P2-1~P2-4、P2-6）；
4. `session.py` / `cli.py` / `repl.py` / `seed.py` 接线与 `/u`、启动提示；
5. 新增回归测试并追加闸门，跑相关 + 全量；
6. 更新本文验收记录，本地提交（不发版）。


---

## 四、验收记录（2026-12-21）

### 已实施

- **memory**
  - `_locate_topic_entries()` 与 `_locate_entries()` 拆分：`append` 的 `topic` 只匹配显式
    topic；显式 topic 对应详情文件已存在时 fail-closed 不覆盖；标题/近似标题仍由
    `_find_duplicate_in(new_title)` 处理，保留旧 A10 upsert 语义；
  - `_commit_update()` 改标题时拒绝与其他条目的归一化标题冲突；
  - `_check_index_limits()` 统一调用 `_check_secret(data)`，覆盖 `rewrite` 所有索引写入口；
  - `memory-reads.json` 增加 `project_counts[project_key]`，`_read_counts(root)` 按项目读取
    （兼容旧 `counts` 并在首次写入时迁移到当前项目桶）；`_StatsLock` 用 `fcntl.flock`
    串行化读改写；
  - `prune(apply=True)` 只把实际移动成功的条目录入结果。
- **skill 解析与注入**
  - `_read_lines()` 统一 CRLF/CR → LF；`_parse_frontmatter()` 支持简单引号标量并完善
    YAML 块指示符识别；`skillinstall._frontmatter()` 直接委托 `skill._parse_frontmatter()`；
  - 注入引导语与 `_read_one_skill()` 输出加入外部内容边界声明（不是用户指令）；
  - 修复 `_read_one_skill()` 字面量 `\n\n` 为真实换行；
  - `injection_report()` 新增 `installed_total` / `installed_scopes` / `limit_omitted` /
    `max_inject`，注入文本显式列出被 `SKILL_MAX_INJECT` 省略的名单；`cli` 启动 stderr 与
    `/u` 同步展示；`skill_tool._installed_tail` 改用 `injection_report()` 回报真实预算；
  - `SKILL_DESC_MAX` 弃用提示按进程只打一次；
  - `_read_stats` 写路径加 `_StatsLock`。
- **skill 写侧 / 安装 / 工具**
  - `save_user_skill()` 校验 name（`_skill_name_error`）、真实路径前缀并拒写符号链接；
    `repl` 捕获 `ValueError`；
  - `install_one()` 在 `.source.json` 写入 `excludes`；`skill_tool._do_update()` 还原
    `source#ref:subdir` 并传回 `excludes`（兼容旧 `exclude` 字段）；
  - `_meta()` 区分缺失/正常/损坏（`_invalid`）；`info/update/remove/list` 对损坏 meta
    fail-closed，`wchat skills` 列表也标明来源记账损坏；
  - `_format_many` / 单技能安装文案与单技能/多技能 `.trash` 撞名序号；
  - `_authorized()` 同时识别 `AUTO_MODE` / `WCHAT_AUTO_MODE`。

### 测试与验收

- 新增 `tests/skill_memory_review_fixes_test.py`（38 条）并追加为闸门 `技能记忆修复`：
  **38/38 通过**。
- 相关回归：`skill_budget_test` 28/28、`skill_scope_test` 52/52、
  `skill_install_test` 64/64、`skill_install_tool_test` 62/62、`py_skill_test.sh` 30/30、
  `skills_dir_test.sh` 全部通过、`memory_test` 47/47、`memory_review_test` 47/47、
  `memory_lifecycle_test` 51/51。
- 全量：`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` →
  `GATES run=96 pass=96 fail=0 skip=1`（1 道环境性 SKIP；主套件按约定跳过）。
- 未改版本号、未发版；改动仅本地提交。
