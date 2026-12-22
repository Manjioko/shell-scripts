# 上下文压缩（compaction）review 修复方案

> 状态:**已完成**（2026-12-22；验收记录见文末）。
> 范围：review 现行压缩机制（`compact_run.compact`、`compaction.apply/due/overflow_kind`、
> `msg.render_for_summary`、主循环触发/重试）后发现的数据丢失、配置崩溃、摘要请求超限、
> 摘要输入丢内容与重复压缩问题。全离线验证；不发布版本，不改 `wchat_py/version.py`。

---

## 一、问题清单与修复决策

### P1-1 `SUMMARY_PIN_MAX` 合并路径 + 摘要失败会丢光旧摘要

- 问题：`compact_run.compact()` 在 `pin >= SUMMARY_PIN_MAX` 时先把 `pin=0`，再调用
  `summarize()`；如果摘要请求失败返回空串，`compaction.apply(..., pin=0, summary="")`
  会走硬截断分支，把所有锁定旧摘要一起丢掉。
- 修复：
  1. 保留 `old_pin`；合并前记录 `start=1`，只有**摘要成功非空**后才把旧摘要合并
     （`apply` 用 `pin=0`）；
  2. 摘要为空/失败时 `apply` 传回 `old_pin`，旧摘要一条不丢；
  3. 日志中的“保留 N 条旧摘要”按实际保留值输出；新增 `SUMMARY_PIN_MAX` 合并失败回归。

### P1-2 `KEEP_MSGS=0` / 负值导致 `IndexError`

- 问题：`keep = int(os.environ.get("KEEP_MSGS") or 16)` 没有下界夹紧；`keep=0` 时
  `cut=total`，随后 `msgs[cut]` 越界；自动压缩外层 `except` 静默跳过，手动 `/compact`
  报 `list index out of range`。
- 修复：`keep` 夹紧到 `max(1, keep)`；同时保留 `cut` 边界保护（不再访问越界下标）；
  补 `KEEP_MSGS=0/-1/abc` 回归。

### P1-3 摘要请求一次性发送整段旧历史（可能自身超上下文）+ 摘要无长度上限

- 问题：
  - 主动阈值是 1M 窗口的 75%（约 750k tokens），但 `summarize()` 把整段旧历史发给
    `FLASH_MODEL`，flash 模型上下文可能远小于主模型；摘要失败则走硬截断（丢上下文）；
  - 提示词要求 500 字但代码不限制返回长度，模型可返回超长摘要直接进入上下文；
  - 摘要请求没有单条消息裁剪。
- 修复：
  1. `summarize_chunked()`：输入按 `SUMMARY_CHUNK_CHARS`（默认 16000 字符）切块，
     逐块调用 `summarize()`，再用一次合并摘要调用产出最终摘要；任意分段摘要失败返回空，
     沿用“失败保留旧摘要 + 硬截断并告警”的安全路径；
  2. `render_for_summary(..., max_msg_chars=...)` 支持单条消息头尾裁剪（默认
     `SUMMARY_MSG_MAX_CHARS=20000`，保留头 70% + 尾 30%）；
  3. `SUMMARY_MAX_CHARS`（默认 2000）强制裁剪最终摘要，附省略号；
  4. 保留 `summarize(text)` 单参接口，兼容测试/调用方打桩。

### P1-4 `render_for_summary()` 丢弃带 `tool_calls` 的 assistant 正文

- 问题：assistant 消息同时有 `content` 和 `tool_calls` 时，只输出 `[assistant → 工具调用]`，
  工具调用前的计划/说明被摘要遗漏。
- 修复：带 `tool_calls` 时先输出 `[assistant] <content>`（有正文时），再输出
  `[assistant → 工具调用] <tool_calls>`；无正文时输出保持原样。

### P2-5 尾部保留按条数不按 token（巨型消息导致压缩无效/反复压）

- 修复：`compact()` 在按 `KEEP_MSGS` 算出初始 `cut` 后，按 `COMPACT_TAIL_MAX_TOKENS`
  （默认 `max(4000, token_threshold // 5)`，env 可覆盖）估算尾部 token；超预算时从尾部
  最旧处前移 `cut`，并跳过整组 tool 消息（绝不留下从 `tool` 开始的非法尾部，也不砍掉
  最后一条当前消息）。

### P2-6 主循环连续重复压缩缺少每轮上限

- 修复：`orchestrate` / `run_turn` 增加 `COMPACT_MAX_PER_TURN`（默认 6）计数上限；
  同一个小轮循环内达到上限后不再自动触发压缩（防止压缩后仍超阈值导致摘要请求连发）。

### P2-7 overflow 字节粗算漏算 tools schema + 错误码下划线不识别

- 修复：
  1. `_retry_after_compact` 的 `est` 加上 `tools.build()` 产出的 schema 字节数（换算成
     `*2//5` token），避免 gate 附近漏判；
  2. `compaction.OVF_SIG` 支持 `context_length_exceeded` 这类下划线/连字符错误码
     （`context[ _-]?(length|window|tokens)`）。

### P2-8 摘要细节

- `summarize()` 在 `content` 为空时回退读取 `reasoning_content`（兼容思考型模型）；
- `_nonstream_msg(..., timeout=None)` 支持显式 timeout；`compact_run.summarize()` 使用
  `COMPACT_TIMEOUT`（默认 120s）避免摘要请求长时间挂起；
- `compact_run` 文案边界：`total <= keep + 1` 与 `cut <= 1` 对齐，避免把“没有可压内容”
  误报成“工具链过长”。

---

## 二、测试计划

新增 `tests/compaction_review_fixes_test.py`（追加到 `tests/run_gates.sh` 末尾，全离线）：

1. `SUMMARY_PIN_MAX` 触发合并时摘要失败：旧摘要全部保留、不出现“保留 0 条旧摘要”；
   合并成功时旧摘要被新摘要替代。
2. `KEEP_MSGS=0/-1/abc` 不抛异常、能正常跳过/使用默认值。
3. `summarize_chunked`：长文本按 `SUMMARY_CHUNK_CHARS` 分多次调用；最终摘要按
   `SUMMARY_MAX_CHARS` 截断；单条消息按 `SUMMARY_MSG_MAX_CHARS` 裁剪；分段失败返回空。
4. `render_for_summary` 保留 assistant content + tool_calls；无 content 保持旧格式。
5. token-aware 尾部：构造巨型尾部消息，超 `COMPACT_TAIL_MAX_TOKENS` 时从尾部前移
   `cut`，但保留最后消息且不产生以 tool 开头的非法尾部。
6. `COMPACT_MAX_PER_TURN` 限制自动压缩次数。
7. `_retry_after_compact` est 包含 tools schema；`overflow_kind("context_length_exceeded") == "sig"`。
8. `summarize` 回退 `reasoning_content`；timeout 透传；`KEEP_MSGS` 文案边界。

回归：`compaction_pin_probe.sh`、`py_compaction_test.sh`、`ctx_budget_test.py`、
`model_loop_review_fixes_test.py`、`session_test.py`、`pkg_integrity_test.py` 及全量。

---

## 三、实施顺序

1. 写入文档；
2. P1-1/P1-2（pinmax 失败保护、KEEP_MSGS 下界）；
3. P1-3/P1-4（chunked summary、摘要/消息上限、render_for_summary 保留 content）；
4. P2-5~P2-8（token-aware 尾部、压缩次数上限、overflow 粗算/错误码、reasoning fallback/timeout/文案）；
5. 新增回归闸门并追加；跑相关 + 全量；更新验收记录；本地提交（不发版）。


---

## 四、验收记录（2026-12-22）

### 已实施

- **P1-1**：`compact_run.compact()` 保留 `old_pin` 与 `merge_pin` 标记；`pinmax` 合并时
  仅在 `summarize_chunked()` 返回非空摘要后才用 `pin=0` 应用，摘要失败传回 `old_pin`，
  旧摘要全部保留；日志保留实际条数。
- **P1-2**：`KEEP_MSGS` 解析后夹紧到 `>=1`；`total <= keep + 1` 与 `cut <= 1` 边界统一，
  不再越界访问 `msgs[cut]`，边界文案改为“未达到压缩门槛”。
- **P1-3**：新增 `summarize_chunked()`：按 `SUMMARY_CHUNK_CHARS`（默认 16000）分块摘要 +
  合并摘要；任一分段失败返回空串走安全兜底；`SUMMARY_MAX_CHARS`（默认 2000）强制裁剪
  最终摘要；`render_for_summary(..., max_msg_chars=)` 支持单条消息裁剪（默认
  `SUMMARY_MSG_MAX_CHARS=20000`）；`summarize()` 保持单参打桩接口。
- **P1-4**：`msg.render_for_summary()` 对带 `tool_calls` 的 assistant 先输出
  `[assistant] <content>`（有正文时），再输出工具调用；无正文保持旧格式。
- **P2-5**：`compact()` 增加 token-aware 尾部裁剪（`COMPACT_TAIL_MAX_TOKENS`，默认
  `max(4000, token_threshold // 5)`），超预算时前移 `cut` 并跳过整组 tool 消息，保留
  最后一条当前消息且不产生以 `tool` 开头的非法尾部。
- **P2-6**：`orchestrate` / `run_turn` 增加 `COMPACT_MAX_PER_TURN`（默认 6）每轮自动
  压缩次数上限。
- **P2-7**：`looputil.estimate_request_tokens()` 计入 `tools.build()` schema 字节；
  `_retry_after_compact` 改用它；`compaction.OVF_SIG` 支持 `context_length_exceeded`
  等下划线/连字符错误码。
- **P2-8**：`summarize()` 在 content 空时回退 `reasoning_content`；`_nonstream_msg`
  新增可选 `timeout` 并由 `COMPACT_TIMEOUT`（默认 120s）透传。

### 测试与验收

- 新增 `tests/compaction_review_fixes_test.py`（22 条），追加为闸门 `压缩修复`：
  **22/22 通过**。
- 相关回归：`compaction_pin_probe.sh` 39/39、`py_compaction_test.sh` 22/22、
  `ctx_budget_test.py` 26/26（网络错误用例 gate 调整为 100000，反映粗算已计入
  tools schema）、`model_loop_review_fixes_test.py` 34/34、`session_test.py` 140/140、
  `pkg_integrity_test.py` 15/15、`apilog_test.py` 41/41、`llm_stream_test.py` 4/4。
- 全量：`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` →
  `GATES run=98 pass=98 fail=0 skip=1`。
- 未改版本号、未发版；改动仅本地提交。
