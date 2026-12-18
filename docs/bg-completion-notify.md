# 后台任务结束自动通知模型(2026-12)

## 问题

`run_shell_command(run_in_background=true)` 的进程由 `bgproc` 会话台账托管:

- TUI 每 0.25 秒 `_bg_refresh()` → `bgproc.snapshot()` 收割退出进程,把事件放进
  `bgproc._EVENTS`;
- 事件原本只在下一次 `_call_llm()` 请求时由 `with_events_note()` 挂到请求尾部,
  不落历史;
- 所以模型结束本轮后若用户不输入,后台任务完成/失败模型永远不知道,只能等下一轮
  或主动调 `background_processes` 轮询。

## 方案(已实施)

### 1. 增强事件与按类型消费

`bgproc` 的退出事件新增 `log` 路径与 `duration` 耗时;`drain_events(kinds=...)` 支持只取
指定类型(保留其余事件)。`format_completion_prompt(events)` 生成自动通知轮的合成内容:

```
【后台任务完成通知（系统自动生成，不是用户的新指令）】
- 后台进程已退出：id=..., PID=..., 命令=..., 退出码=..., 耗时=..., 日志=...
请根据上述状态向用户汇报结果；如需查看实际输出，请使用 read_file 读取日志路径...
```

只描述状态/退出码/耗时/日志路径,**不把整份日志塞进上下文**;模型需要时用 `read_file` 读。
用户手动点后台栏 `×` 的 `user_stopped` 事件**不主动发起对话**,继续留在队列里由下次
主请求的 `with_events_note` 告知模型。

### 2. TUI 空闲自动续轮

- 触发点:`_bg_refresh()`(0.25s 定时 + on_mount 初刷)与 `_on_turn_done()` 结束后;
- 仅当 `_busy == False`、无 `_pending` 用户消息、无打开的弹窗(`screen_stack` 只有主屏)时
  才取 `exited` 事件并触发;忙时不并发,事件留给当前轮下一次 LLM 调用或空闲后补发;
- 一次取出的多个退出事件合并成**一轮**通知;UI 显示一行灰色
  `（后台任务已结束，自动通知模型继续：id(PID)…）`,不伪造用户输入回显;
- 合成通知作为一条系统生成的 user 消息进入会话历史,模型回复正常流式上屏并可继续调用
  工具(读日志、查 `background_processes`、执行后续命令);
- 防循环:
  - `WCHAT_BG_NOTIFY=0` 关闭自动通知(事件仍保留给下次请求);
  - `WCHAT_BG_NOTIFY_MAX`(默认 **3**)限制每个用户交互轮内连续自动续轮次数;达到上限后
    事件留在队列,等用户下次输入时注入;用户任何输入会重置连续计数;
  - auto 模式默认**允许**自动续轮(仍受同一链上限约束),并在 auto 签字面板中写明规则
    与关闭开关。

### 3. 模型侧行为引导(避免擅自轮询 / sleep)

自动通知只是服务端能力;如果不告诉模型,它仍可能按旧习惯用 `sleep` / `tail -f` 或循环调
`background_processes` 等待。为减少这种浪费,同时更新了:

- `run_shell_command` 后台启动返回文案:去掉旧的"用 shell 工具执行 tail -f 日志"建议,
  明确告诉模型「任务自然结束且空闲时 wchat 会自动发起一轮通知;不要用 sleep / tail -f /
  循环调用 background_processes 轮询等待;需要看当前全量再调 background_processes」;
- `tools_spec.json` 的 `run_shell_command` 与 `background_processes` 描述同步写入该纪律。
  (这是行为引导软约束,不是硬阻断;模型若不遵守仍可调工具,但提示词每次都随 tools 发送。)

## 关键文件

- `wchat_py/bgproc.py`:事件字段、`drain_events(kinds=...)`、`format_completion_prompt`
- `wchat_py/tui.py`:`_maybe_bg_notify` / `_bg_refresh` / `_on_turn_done` / 续轮计数
- `wchat_py/auto_enable.py`:auto 签字面板说明
- `tests/bgproc_test.py`:第 9–11 节覆盖事件/prompt、空闲触发/忙不并发/手动停止不触发/
  关闭开关/链上限/用户输入重置、auto 面板

## 验证

- `tests/bgproc_test.py` **52/52**(原 34 + 新增 18 条)
- 全量 `FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` → `pass=92 fail=1 skip=1`:
  `后台进程` 52/52、`TUI功能` 394/394、`TUI视觉` 187/187、`REPL循环` 49/49 全绿;
  唯一失败仍是既有 `.scratch/proto_v4.py` 触发的 `Python版本` 环境项,与本次无关。
- 按用户要求**暂不发版本**:未改版本号、未打 tag/Release。
