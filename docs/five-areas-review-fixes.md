# 压缩 / MCP / 技能 / 记忆 / 硬墙 第二轮 review 修复

日期：2026-12-31。全离线修复与验证，不发版。

## 压缩
- `compact_run.compact()`：`SUMMARY_PIN_MAX` 合并旧摘要时，`cut` 强制越过全部旧摘要
  (`cut = max(cut, 1 + pin)`)。此前 `KEEP_MSGS` 较大时旧摘要会留在 tail，
  `apply(pin=0)` 后新摘要 + 旧摘要 2..N 并存，与新摘要“已合并为 1 条”不符。
- 若 `apply` 后历史字节完全相同（合并失败且无可截断），返回 `changed=False`，
  不再把 token 计数清零、也不触发无意义的 overflow 重试。

## MCP
- `mcp_admin` 的探测/重试/重启受策略门控：`-no-mcp` / `-mcp=off` / `auto` 档未启用时
  拒绝 retry、restart_daemon、status probe=true；`mcp_boot.ensure_ready()` 也检查
  `MCP_DISABLE=1`，堵住模型绕过关闭状态重新启用 MCP。
- `restart_daemon`：`daemon_pid()` 与归属标记都未知时 fail-closed 拒绝，不再可能误停
  全机共享 daemon。
- `mcp_bridge.daemon_stop()`：非零退出（`_run` 返回 err）不再当成功，避免提前清掉
  owner marker 留下孤儿。
- `_adopt_daemon_after_probe()`：已有归属不会被 re-probe / status probe 清零。
- 第二次自动探测补 `KeyboardInterrupt` 处理，不卡在 `busy`、不残留 owners。
- `mcp_cmd._load()`：清单顶层不是 JSON 对象时抛可读 `ValueError`。
- `mcp_boot._skip_mcp()`：只认首个裸参数为子命令，`-st mcp` / `-mcp -st mcp`
  不再被误跳。

## 技能
- `skillinstall` 新增 `_safe_subdir()`：`#ref:subdir` / `--subdir` 的 realpath 必须仍在
  本次抓取的来源树内，堵住指向 `/tmp` 或 `../../..` 的越权扫描/复制。
- `preview_and_install()` 支持 `only_names` 预筛选，多技能来源的 update 能只更新目标技能。
- 解压前检查 zip/tar 声明展开大小（200MB）与条目数（5000），tar 拒绝 FIFO/设备等
  非常规成员，防压缩炸弹在 `inspect_skill` 前写满磁盘。

## 记忆
- 索引行解析：行尾括号内容必须像合法归一 topic 才当作 topic（`TUI bug (Ctrl+C)` 不再
  被拆成 title=`TUI bug` / topic=`Ctrl+C`，可正常 update/forget）。
- `action=read` 用规范化定位条目后再记使用统计，`.md` 别名不再记到错误 key 致淘汰建议
  误报 never read。

## 硬墙
- `hd.write_targets()`：`of=` 只对 `dd` 生效（修复误伤 `echo "of=..."`）；补
  `cp/mv -t/--target-directory`（只把目标目录当写目标，源不算）；支持 `>& file` 写文件。
- `hardwall.rule()`：H14 白名单放行不再提前 return，继续检查 H10/H11/H12。
- H2 词法兜底支持 `curl | tee | bash` 多级管道与 `|&`。
- H14 识别 `bash -lc/-o pipefail -c`、`bash -c "a; b"`、`timeout 60 brew …`、
  `2>/dev/null brew …` 等包装/重定向前缀。
- H12 词法重建保留 token 引号（带空格路径不再被拆碎）；`/dev/*` 不再整体豁免，
  只豁免 `/dev/null|stdin|stdout|stderr|zero`；`>&`/`-t` 写目标纳入 H11/H12。
- `pathrule.link_escapes_root()`：相对符号链接按“链接所在目录”解析，不再误判工作根内
  链接为 LINK。
- `toolrun` 的 `list_dir` / `read_file` / `grep` 相对路径统一按 `WORK_ROOT` 解析，
  修掉 `cwd != WORK_ROOT` 时 guard 与执行落到不同目录导致的凭据读绕过。

## 验证
相关回归：
- `mcp_review_fixes_test` 51/51、`skill_memory_review_fixes_test` 47/47、
  `compaction_review_fixes_test` 25/25、`wall_review_fixes_test` 105/105。
- `mcp_admin_test` 57/57、`mcp_cmd_test` 62/62、`mcp_manage_test` 67/67、
  `py_mcp_boot_test` 123/123、`skill_install_test` 64/64、`skill_install_tool_test` 62/62、
  `skill_scope_test` 52/52、`skill_budget_test` 28/28、`memory_lifecycle_test` 51/51、
  `memory_review_test` 47/47、`memory_test` 47/47、`ctx_budget_test` 29/29。
- 全量：`env -u NO_COLOR TERM=xterm-256color FLASH_MODEL=deepseek-chat bash tests/run_gates.sh --main`
  → `GATES run=104 pass=104 fail=0 skip=0`。
