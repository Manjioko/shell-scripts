# 模型主 loop review 修复方案

> 状态:**已完成**（2026-12-22；验收记录见文末）。
> 范围:根据上一轮对模型主循环（`session.orchestrate` / `cli.run_turn` / `_call_llm` /
> 历史加载 / 工具结果链路 / TUI worker 接线）的 review，修复状态丢失、静默失败、
> 历史清理、畸形工具调用、异常配对、输出上限与取消语义问题。全离线验证。
> 不发布版本，不改 `wchat_py/version.py`。

---

## 一、问题清单与修复决策

### P0-1 orchestrate 压缩/越界重试丢失当前轮用户消息与工具轮

- 问题：`session.orchestrate()` 只在轮末写回 `session.messages_json`，循环内部用户消息、
  pending 补充消息和工具轮都只存在于局部 `msgs`。循环内自动压缩、或越界错误触发的
  `_retry_after_compact()` 压缩的是**本轮开始前的旧 session 历史**，随后
  `msgs = messages_list(session.messages_json)` 会用旧历史覆盖当前 `msgs`，导致：
  - 首轮前主动压缩：新用户问题消失；
  - 工具轮中压缩：用户问题 + 已完成工具轮全部消失；
  - overflow 重试：重发旧历史（没有当前问题/工具结果），甚至“成功”返回。
- 修复：
  1. 在 `orchestrate()` 内定义统一的 `_persist()`，每次追加 user / pending / assistant
     tool_calls / tool 结果后同步 `session.messages_json` 与 `msg_count`；
  2. 压缩前先 `_persist()`，让 `compact_run.compact(session)` 总是基于**当前完整 msgs**；
     仅在压缩 `changed=True` 时重载 `msgs`；
  3. 越界重试前同样 `_persist()`，重试后从 session 重载并 `_persist()`；
  4. 补回归：首轮前压缩、工具轮中压缩、overflow 重试均保留当前 user/tool 消息。

### P1-1 `_call_llm()` 不检查子进程退出码 / 忽略 finish_reason / stdin 异常

- 问题：
  - `p.wait()` 返回值被丢弃；子进程非零退出且没有 `{"t":"error"}` 时 `_call_llm`
    返回 `("", [], None)`，主循环当成正常空回复并保存空 assistant 消息；
  - `llm.encode_chunk` 已发出 `done` 事件，但 `_consume_stream` 完全忽略；
    `finish_reason=length/content_filter` 时输出被静默截断；
  - `p.stdin.write(...)` 异常（子进程提前退出/损坏）直接冲出主循环。
- 修复：
  1. `_consume_stream(..., meta=None)` 记录 `finish_reason`（兼容原 3 参数调用）；
  2. `_call_llm` 捕获 `p.wait()` 返回码；非零且无 error 时合成明确错误返回；
  3. `finish_reason` 属于 `length`/`max_tokens` 或 `content_filter` 时向 stderr 输出
     可见告警，并在返回文本尾部附告警（保证 TUI/非 TUI/历史都可见）；
  4. `p.stdin.write` 包 try/except，失败时清理临时 ref_map、杀子进程并返回错误；
  5. `attach_ref_map` 临时文件在 Popen 失败/写失败路径也清理。

### P1-2 历史工具消息清理：多工具结果被误删 + Python `/l` 未调用

- 问题：
  - `history.drop_orphan_tools()` 只允许“紧挨着 assistant 的第一条 tool”，
    `assistant(tool_calls=[a,b]) → tool a → tool b` 会把 `tool b` 当孤儿删掉，
    留下不完整 tool_calls 导致下一轮 400；
  - Python `/l` 载入历史未调用 `drop_orphan_tools`（旧 bash `get_history` 有），
    损坏/旧历史中的孤儿 tool 直接进入 session。
- 修复：
  1. 重写 `drop_orphan_tools()`：遇到带 `tool_calls` 的 assistant 时，收集其所有
     call id，并消费其后**连续的** tool 消息；只保留有匹配结果的 tool_calls，
     未匹配的 tool 消息丢弃；assistant 若仍有内容且没有任何完整调用则降级为纯 assistant；
  2. `repl._default_meta` 的 `/l` 加载分支在刷新 system 前调用 `drop_orphan_tools`；
  3. 更新 `tests/py_history_test.sh` 对“assistant 声明了但无结果”的预期，并新增多工具回归。

### P1-3 `run_turn()` 缺 id 工具调用返回三元组

- 问题：`run_turn()` 在工具调用缺 id 时 `return ("", None, "错误...")`，破坏返回
  int 退出码契约，流箱也没关闭；且与 `orchestrate()`（缺 id 合成 `call_i`）不一致。
- 修复：
  1. 两条 loop 统一畸形 tool_call 策略：
     - 缺 id：合成稳定 id（`call_<index>`），正常执行（与 orchestrate 一致）；
     - 空 name：不执行，补配对的 error tool 结果；assistant 历史里的空 name 用
       占位名 `__invalid_tool_call__`，避免下一轮携带空 function name；
  2. `run_turn()` 空 name 分支补 tool 结果后 `continue`，不再返回非 int；
  3. 保留 `toolstream_test` 依赖的 `_tcn.strip()/_tci.strip()` 守卫结构（源码/ AST 锁）。

### P1-4 LLM / 工具未捕获异常丢失当前用户消息与已完成工具轮

- 问题：`orchestrate()` 只在正常/Aborted/err 分支写回 session；`call_llm` 或 `run_tool`
  抛非预期异常时，session 仍停在轮前，TUI 只显示一句“处理失败”，用户输入和已完成
  工具轮丢失；`run_turn` 会直接崩溃。`run_tool` 异常还会破坏 assistant/tool 配对。
- 修复：
  1. `orchestrate()` 每次变更即时 `_persist()`；`call_llm` 抛普通异常时转为错误文本
     返回并保留 session 当前状态（同时写 stderr 便于 TUI 显示）；
  2. `run_tool` 调用包 try/except，异常也作为配对的 error tool 结果回给模型继续；
  3. `run_turn()` 的 `run_tool` 同样包 try/except；`_call_llm` 普通异常时关闭流箱、
     输出错误并返回 1；
  4. 工具结果入历史前统一经 `_trunc_for_context`（图片 IMGJSON 分支先解析再处理）。

### P1-5 `web_fetch` 丢失 20,000 字符上限

- 问题：旧 bash 有 `WEB_MAX_CHARS=20000` 按行截断；Python `toolrun` 直接返回整页文本，
  且主循环对非 shell 工具无统一截断入口。
- 修复：
  1. `web_fetch` 支持 `WEB_FETCH_MAX_CHARS` / 旧名 `WEB_MAX_CHARS`（默认 20000），
     超限按行截断并附“内容过长仅返回前 N 字符”说明；
  2. 主循环对非 IMGJSON 工具结果统一过 `_trunc_for_context`，作为后续新工具的兜底。

### P2-1 `run_turn()` overflow 重试前不重置流箱/思考/残留文本

- 修复：`_retry_after_compact` 返回 True 后先 `box.close()`、清空 `reason` 列表和
  `last_text`，再 `continue` 重发。

### P2-2 `_retry_after_compact()` 不判断压缩是否真的发生

- 修复：读取 `compact_run.compact()` 返回的 `changed`；未改变时标记本轮不再重试并
  返回 False，不打印“已压缩重发”的假话；仅在确实改变后提示并返回 True。

### P2-3 畸形工具调用两条 loop 一致性

- 已并入 P1-3：统一缺 id 合成、空 name 配对错误结果 + 历史占位名。

### P2-4 取消请求时同一批剩余工具仍继续执行

- 修复：`orchestrate()` 每次工具调用前检查 `cancel.cancelled()`；取消时对当前及剩余
  未执行调用逐个补配对结果（“用户中断，本次工具调用未执行”），`_persist()` 后抛
  `Aborted(kept_msgs=...)`，不再继续执行或发下一次 LLM 请求。

### P2-5 `orchestrate()` 自己回填 usage

- 修复：在成功返回、错误返回前调用 `refresh_usage(session)`，使直接调用
  `orchestrate()` 的路径也能更新 `last_prompt_tokens`/缓存/活图数（TUI 原调用幂等）。

### P2-6 轮内持久化

- 已并入 P0-1/P1-4：`_persist()` 在 user / pending / 每个 tool round 后同步写回
  `session.messages_json` 与 `msg_count`，降低崩溃丢整轮风险。

---

## 二、测试计划

新增 `tests/model_loop_review_fixes_test.py`（追加到 `tests/run_gates.sh` 末尾，全离线）：

1. orchestrate 首轮前压缩、工具轮中压缩、overflow 重试压缩均保留当前 user/tool。
2. `_call_llm`：子进程非零退出且无 error 事件 → 返回明确 error；`finish_reason=length`
   → 可见告警；`stdin.write` 异常 → 返回 error 不抛。
3. history：多 tool 结果全保留、缺结果 assistant 安全处理；Python `/l` 载入会清理孤儿。
4. `run_turn`：缺 id 合成并执行、空 name 不执行且补配对错误结果、返回 int；异常
   LLM/工具不丢状态；overflow 重试前清残留渲染。
5. orchestrate：`call_llm`/`run_tool` 异常后 session 保留当前 user；工具异常产生配对
   error tool；取消后剩余工具不执行且历史配对完整；usage 回填 session。
6. `web_fetch` 截断上限（`WEB_FETCH_MAX_CHARS`/`WEB_MAX_CHARS`）与主循环通用截断。
7. `_retry_after_compact` 在 compact `changed=False` 时返回 False。

并回归：`py_history_test.sh`、`session_test.py`、`ctx_budget_test.py`、
`toolstream_test.py`、`toolargs_test.py`、`orchestrate_e2e.py`、`repl_test.py`、
`tui_test.py`、`llm_stream_test.py` 及全量闸门。

---

## 三、实施顺序

1. 写入本文档；
2. P0-1 + P2-1/2/5/6（orchestrate 状态保存/压缩/重试/usage）；
3. P1-2（history 清理 + `/l` 接线）；
4. P1-1（`_call_llm` rc/finish_reason/stdin）；
5. P1-3/P2-3/P2-4（run_turn 与 orchestrate 畸形调用、异常配对、取消）；
6. P1-5（web_fetch/工具输出上限）；
7. 新增回归测试并追加闸门；跑相关 + 全量；更新本文验收记录；本地提交（不发版）。


---

## 四、验收记录（2026-12-22）

### 已实施

- **P0-1 / P2-6**：`session.orchestrate()` 增加 `_persist()`，在 user / pending /
  assistant tool_calls / 每个 tool 结果后同步 `session.messages_json` 与 `msg_count`；
  压缩前先同步当前 `msgs`，仅 `compact changed=True` 时重载；overflow 重试同样基于
  当前 session 并重载，修复压缩/重试丢当前 user 与工具轮。
- **P1-1**：`_consume_stream(..., meta=None)` 记录 `finish_reason`；`_call_llm` 检查
  `p.wait()` 返回码并在无 error 事件时合成错误；`length`/`max_tokens`/`content_filter`
  向 stderr 与返回文本附可见告警；`stdin.write` 异常转错误返回并清理 ref_map 临时文件。
- **P1-2**：重写 `history.drop_orphan_tools()`：按 assistant 的 `tool_calls` id 集合
  消费其后连续 tool 消息，保留全部并行配对结果、去掉未配对 tool_call 与孤儿 tool，
  有正文的缺失结果 assistant 降级为普通 assistant；`repl._default_meta` 的 `/l`
  加载分支接入该清理。更新 `tests/py_history_test.sh` 并补并行多工具用例。
- **P1-3 / P2-3**：新增 `wchat_py/looputil.py` 统一 `wire_tool_calls()` /
  `finish_warning()` / `tool_result_content()`；两条 loop 统一：缺 id 合成 `call_<i>`，
  空 name 不执行并补配对 error tool 结果，assistant wire 中空 name 用
  `__invalid_tool_call__` 占位；`run_turn()` 不再返回三元组，缺 id 真实执行并返回 int。
- **P1-4**：`orchestrate()` `call_llm` 普通异常转错误返回且保留 session；`run_tool`
  异常在两条 loop 都转配对 error tool 结果；`run_turn` LLM 异常关箱、写 stderr、返回 1。
- **P1-5**：`web_fetch` 恢复 `WEB_FETCH_MAX_CHARS` / 旧名 `WEB_MAX_CHARS`（默认 20000）
  按行截断并附截断说明；主循环非 IMGJSON 工具结果统一经 `looputil.tool_result_content`
  → `_trunc_for_context`。
- **P2-1/2**：`run_turn` overflow 重试前关箱/清 `reason`/清 `last_text`；
  `_retry_after_compact` 读取 compact `changed`，未改变时返回 False 且不打印假重试提示。
- **P2-4**：`orchestrate` 每次工具执行前检查取消标志；取消时剩余调用补
  “未执行”配对结果并持久化后抛 `Aborted`，不再执行/请求下一轮。
- **P2-5**：`orchestrate` 在正常/错误返回前调用 `refresh_usage(session)` 回填 usage。

### 测试与验收

- 新增 `tests/model_loop_review_fixes_test.py`（34 条），追加为闸门 `模型主循环修复`：
  **34/34 通过**。
- 既有相关闸门回归全过：`session_test` 140/140、`ctx_budget_test` 26/26、
  `toolstream_test` 19/19、`toolargs_test` 48/48、`orchestrate_e2e` 13/13、
  `repl_test` 49/49、`tui_test` 399/399、`llm_stream_test` 4/4、
  `py_img_lifecycle_test` 49/49、`interrupt_e2e` 6/6、`py_history_test` 29/29。
- 全量：`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` →
  `GATES run=97 pass=97 fail=0 skip=1`。
- 未改版本号、未发版；改动仅本地提交。

---

## 五、第二轮 review 修复（2026-12-31）

针对主循环各支点继续排查，确认并修复 4 个具体问题：

1. **标题生成把完整历史发给标题模型**（`cli._gen_title`）：
   原来直接附加指令发送整份 `messages_json`，包含 system（技能/记忆/MCP 注入）、
   全部 tool 结果、图片 caption 与 `[[IMGREF:...]]` 标记；既烧 token（apilog 审计 A1
   “非主对话带大上下文”），也容易被内部文本影响标题。新增
   `looputil.title_messages()`：只取 user/assistant 正文，剔除 system/tool、图片说明与
   `IMGREF` 标记，按 `TITLE_INPUT_MAX_CHARS`（默认 4000，保留头尾）截断后单条发送。
2. **pending 图片编号与主消息/多轮 pending 撞号**（`session.orchestrate`）：
   `_pend_img_base` 每小轮都从 0 开始，且不累计主消息已发图片，导致主消息已有图1时，
   后续 pending 仍从图1开始；多次 pending drain 也各自从图1开始。改为轮内维护
   `_turn_img_base`，主消息按 `len(input_images)` 初始化，pending 处理完继续递增。
3. **审批判定首字符兜底误放行**（`cli._parse_verdict`）：
   英文自然语言句子以 Y 开头（如 `Your command is safe` / `You should run this`）
   会被 `head[:1] == "Y"` 兜底判成放行。收紧为 Y 后必须结束或非 ASCII 字母数字
   （兼容 `Y安全`、`Y：...`），其余 fail-closed 返回 `None`。
4. **`run_turn` 缺少端点拒图自愈**（与 `orchestrate` 漂移）：
   单轮模式工具（如 `read_image`）挂图后若端点报“不支持图片输入”，原来直接失败返回 1。
   改为复用 `looputil.vision_unsupported()` / `drop_images_for_vision()`：回收全部活图、
   关流箱、清残留文本与思考，自动重试一次不带图请求。

回归：`ctx_budget_test`（29/29，新增标题输入裁剪/剔除断言）、
`image_input_review_fixes_test`（43/43，新增主消息+两轮 pending 编号 1/2/3 断言）、
`autojudge_test`（28/28，新增英文 Y 句不误放行）、
`model_loop_review_fixes_test`（35/35，新增 run_turn 拒图重试）、
`layout_test`（38/38，cli.py 仍在行数上限内）。
