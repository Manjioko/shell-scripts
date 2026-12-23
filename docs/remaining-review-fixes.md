# 剩余模块 review 修复方案

> 状态:**已完成**，本轮不发布版本、不改版本号。
> 范围:本轮对文件/工具链、配置与启动、自动档位、消息辅助、Web 抓取、TUI 非图片部分、
> 音频字幕链路等剩余模块 review 发现问题的修复。

## 一、修复清单

### P0-1 `write_file` 写入失败假报成功
- 问题:`open/write` 的 `OSError` 被吞掉,只判断 `os.path.exists`;目标已存在但只读/磁盘满时
  仍返回 `✅ 已写入`,模型误以为修改成功。
- 修复:捕获 `OSError` 返回明确错误;写入后读取校验字节完全一致;相对/绝对路径语义不变;
  结尾已有换行时不再重复追加换行。

### P0-2 `edit_file` 改坏非 UTF-8 文件 / 丢尾换行
- 问题:`decode("utf-8","replace")` 后写回会永久破坏非 UTF-8 文件;`rstrip("\n")` 导致
  编辑后文件末尾换行全部丢失。
- 修复:严格 UTF-8 解码,非 UTF-8 明确拒绝且不改盘;保留原始尾部换行;捕获读写 OSError。

### P0-3 工具输出字面 `\n` 与 grep 错误归因
- `filefmt.read_fmt` / `list_dir` / `grep` 头部与分隔从字面 `\n` 改为真实换行;
  同步更新 `tools_run_parity.py`、`filefmt_paging_test.py`、`py_filefmt_test.sh`。
- `grep` 捕获 stderr、检查返回码(rc>1/超时/无法启动 → 明确错误,不再说“未找到匹配”),
  支持 `GREP_TIMEOUT`(默认 30s)。
- `list_dir` 读取目录权限失败不再显示 `(空)`,改明确报错。

### P0-4 `auto=read` 档位与 `WCHAT_AUTO_MODE` 口径不一致
- `Session.auto_tiers` 默认值/`from_env` 默认加入 `read`(顺序 sandbox/full/read),`enter_auto`
  可接受 read;
- 新增 `auto_enable.current_mode()` 统一双识别 `AUTO_MODE` / `WCHAT_AUTO_MODE`;
- `approve._path_guard` auto 档覆盖 read/sandbox/full:越界读自动放行并写 `auto_allow` 审计,
  越界写 read/sandbox 拒绝、full 仅 `--allow-write` 名单放行;
- `toolrun.run_shell_command` / `cli._shell_approved` 改用统一 helper。

### P0-5 `msg.auth_add(..., keep=0)` 复制 system 与整段历史
- Python `msgs[-0:] == msgs[0:]` 导致 `[system]+[system,...]`。
- 修复:`keep<=0` 走“不裁剪”分支(只 append),`keep>0` 才按 `system + 最近 2*keep` 裁剪。

### P0-6 `runtime._load_ct_config` env 有 key 时跳过整份配置
- 修复:只跳过文件里的 `API_KEY`/`WCHAT_API_KEY` 对显式环境凭据的覆盖,
  `BASE_URL`/`FLASH_MODEL`/`CTX_WINDOW`/`TTS_*`/`SUBTITLE_*` 等仍加载且环境变量优先。

### P0-7 切到缺项模型组时残留旧厂商配置
- `reload_ct_config()` 先校验 `BASE_URL/WCHAT_API_KEY/FLASH_MODEL` 齐全,缺项抛
  `RuntimeError` 且不修改环境;`PRO_MODEL` 缺省回退 `FLASH_MODEL`;
- `setup._model_switch()` 切换前同样校验组内必需键,缺项拒绝切换;
- 配置写操作(`write_group`/`_save_lines`/`_model_switch`)增加 `config.lock` flock 串行化。

### P1-8 Web 抓取
- `webs.html_to_text()` 保留 `<pre>` 缩进与行结构,普通文本仍压空白;
- 新增 `webs.decode_html()`:按 HTTP Content-Type / HTML meta charset 解码(utf-8/gb18030 兜底);
- `web_fetch` 按 `WEB_FETCH_MAX_BYTES`(默认 2MB)限制下载读取,截断时给出说明;
- 兼容旧测试桩只实现无参 `read()` 的情况。

### P1-9 TUI 文件预览 / 视频帧缓存
- 文本预览改为 `islice(MAX_LINES+1)` 只读前 6000 行,不再 `readlines()` 载入整份大文件;
  显式 UTF-8(replace)读取;
- 视频首帧缓存改到 `CT_HOME/cache/video_frame/<pid>`;启动清理 >7 天陈旧目录、退出清理
  本进程目录;
- git 轮询线程 `call_from_thread` 失败时复位 `_git_poll_busy`,避免轮询永久停摆。

### P1-10 字幕 WAV 读取位深
- `subtitle_asr.load_wav_16k()` 按 `getsampwidth()` 支持 8/16/24/32-bit PCM,
  校验未压缩 PCM;时长用 `nframes/framerate`,不再假设 16-bit。

### P2-11 自举
- `bootstrap._re_exec()` 在 `os.execv` 失败回退时恢复原 `WCHAT_BOOTSTRAPPED`,
  避免失败后残留“已自举”标记。

## 二、测试与验收

新增 `tests/remaining_review_fixes_test.py`(24 条,追加闸门 `剩余修复`),覆盖上述每条修复;
同步更新了 `tools_run_parity.py`、`filefmt_paging_test.py`、`py_filefmt_test.sh`、
`subcmd_test.py`(配置组 fixture 补齐必需字段)。

---

## 三、验收记录(2026-12-23)

- 新增 `tests/remaining_review_fixes_test.py`(24 条),追加闸门 `剩余修复`:**24/24 通过**。
- 同步更新的既有闸门:`filefmt_paging_test.py` 29/29、`py_tools_run_test.sh` 23/23、
  `py_filefmt_test.sh` 23/23、`py_msg_test.sh` 24/24、`subcmd_test.py` 47/47、
  `tui_test.py` 400/400、`setup_test.py` 134/134、`bootstrap_test.py` 34/34。
- 全量:`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` →
  `GATES run=101 pass=101 fail=0 skip=1`。
- 未改版本号、未发版、未推送；改动仅本地提交。
