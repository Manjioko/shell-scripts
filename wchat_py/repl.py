#!/usr/bin/env python3
"""REPL 读行循环骨架（B 阶段主循环迁移第二刀）。

职责：读行 → `cmdline.classify` → 分发：
  · text   → `on_text(arg)`（默认接 `cli.run_turn`，单轮已有 1c/run_turn）
  · quit   → 结束
  · 其余   → `on_meta(action, arg)`（默认打印"尚未在 Python 主循环实现"占位，副作用逐步迁）

只做**循环与分发**，不碰 tty/信号/网络——便于用假 stream + 假 handler 单测。
"""
import os
import re
import shutil
import subprocess
import sys

from wchat_py.cmdline import classify


def _msg_content_text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        texts = [p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text"]
        nimg = sum(1 for p in c if isinstance(p, dict) and p.get("type") == "image_url")
        t = "\n".join(x for x in texts if x)
        if nimg:
            t += ("\n" if t else "") + "[含 %d 张图片]" % nimg
        return t
    return ""


def _clip_line(s, n=200):
    return s if len(s) <= n else s[:n] + "…"


def _skill_save_scope(arg=None):
    """`/skill` 保存作用域:显式 project/global,缺省仓库内=项目、仓库外=全局。"""
    from wchat_py import skill as _sk
    raw = (arg or "").strip().lower()
    if raw in ("", "auto"):
        try:
            from wchat_py import project as _proj
            return "project" if _proj.in_git_project() else "global"
        except Exception:
            return "global"
    if raw in ("project", "项目", "proj", "p"):
        return "project"
    if raw in ("global", "全局", "user", "g"):
        return "global"
    raise ValueError("作用域只能是 project 或 global(收到 %r)" % (arg,))


_BG_NOTIFY_HEAD = "【后台任务完成通知（系统自动生成，不是用户的新指令）】"


def _is_bg_notify_content(content):
    return str(content or "").lstrip().startswith(_BG_NOTIFY_HEAD)


def bg_notify_summary(content):
    """历史回看里的后台自动通知:压缩成一行系统提示,不展示模型指令正文。"""
    n = 0
    for ln in str(content or "").splitlines():
        if ln.strip().startswith("- "):
            n += 1
    tail = " · %d 项" % n if n else ""
    return "⚙ 后台任务完成通知（系统自动生成）" + tail


def history_visible_items(msgs):
    """历史回看只保留"对话内容":过滤 tool 结果、assistant.tool_calls、思考与空轮。

    返回 [(kind, role, content, raw_msg)],kind ∈ {"user", "assistant", "bg_notify"}。
    TUI 原生渲染与非 TUI 的 `_render_history` 共用这一份过滤,避免口径漂移;
    过滤在 HIST_MAX 截断之前做,防止工具消息把真正的问答挤出可视范围。
    """
    items = []
    for m in (msgs or [])[1:]:
        if not isinstance(m, dict):
            continue
        role = m.get("role", "")
        content = _msg_content_text(m.get("content"))
        if role == "user":
            if not content.strip():
                continue
            if _is_bg_notify_content(content):
                items.append(("bg_notify", role, content, m))
            else:
                items.append(("user", role, content, m))
        elif role == "assistant":
            # 工具调用/思考是过程信息,历史回看不展示;没有正文的纯工具轮直接跳过
            if not content.strip():
                continue
            items.append(("assistant", role, content, m))
    return items


def _render_history(msgs, header=""):
    """把加载的历史按"干净对话"渲染成 markdown(过滤 tool/工具调用/思考/空轮)。
    TUI 装了 history hook 时交给它**原生逐条渲染**(header=切换到…);否则走 stdout markdown。"""
    try:
        from wchat_py.render import history_hook
        _h = history_hook()
        if _h is not None:
            _h(msgs, header)
            return
    except Exception:
        pass
    from wchat_py.render import render_markdown
    parts = []
    for kind, role, content, _m in history_visible_items(msgs):
        if kind == "bg_notify":
            parts.append("## 系统通知")
            parts.append("*%s*" % bg_notify_summary(content))
        else:
            parts.append("## " + role)
            parts.append(content)
        parts.append("")
    if parts:
        try:
            sys.stdout.write(render_markdown("\n".join(parts)))
        except Exception:
            sys.stdout.write("\n".join(parts))
    else:
        sys.stdout.write("⚠️ 历史记录为空\n")
    sys.stdout.flush()


def _default_meta(action, arg, session=None):
    from wchat_py.session import Session as _S
    sess = session if session is not None else _S.from_env()
    if action == "help":
        from wchat_py.cli import help_user
        help_user()
        return True
    if action == "usage":
        from wchat_py.cli import inp_msg
        from wchat_py.session import Session, usage_lines
        for ln in usage_lines(sess):
            inp_msg(ln)
        return True
    if action == "list_history":
        import glob as _glob
        import json as _json
        d = os.environ.get("WCHAT_HISTORY_DIR", "")

        def _history_files():
            files = []
            for f in _glob.glob(os.path.join(d, "*.json")):
                try:
                    files.append((os.path.getmtime(f), f))
                except OSError:
                    pass
            files.sort(key=lambda x: (-x[0], x[1]))
            return files

        files = _history_files()
        if not files:
            sys.stdout.write("(无历史)\n")
            return True
        names = [os.path.basename(f).replace("\n", " ").replace("\r", " ").replace("\t", " ")
                 for (_mt, f) in files]
        # TUI 下:把候选交给 HistoryPickModal 在**弹窗里分页展示**(用户实测"看不到列出的历史记录"
        # 就是因为只把列表打到被弹窗遮住的背景)。非 TUI 仍把列表打到 stdout 再 readline。
        try:
            from wchat_py import render as _render
            _tui = _render._LINE_HOOK[0] is not None
        except Exception:
            _tui = False
        if not _tui:
            sys.stdout.write("请从以下编号中选择你要加载的历史记录：\n")
            for i, name in enumerate(names):
                sys.stdout.write("%d. %s\n" % (i + 1, name))   # 1 基(用户要求:更直观)
            sys.stdout.write("_>"); sys.stdout.flush()
        try:
            from wchat_py.render import read_line as _read_line
            # TUI 下 stdin 归事件循环,readline 不可用 → read_line 弹(可带列表的)输入框;
            # 非 TUI 退回 readline(列表已打到 stdout,choices 传 None 被忽略)。
            _raw = _read_line("选择要加载的历史记录",
                              choices=(names if _tui else None))
        except KeyboardInterrupt:
            sys.stdout.write("\n"); sys.stdout.flush()
            return True
        except Exception:
            _raw = ""
        # `None` = 用户按 Esc 取消 → 直接放弃,不加载任何历史(旧实现把取消当成空串,
        # 又被下面 `if not num: num="1"` 兜成"第 1 条",于是"Esc 取消却默默选了第一条")。
        if _raw is None:
            return True
        # 弹窗里可能已经把某些历史移到 .trash(行尾 ×):编号必须按**当前目录**重新扫描解析,
        # 不能复用打开菜单时的旧 files 快照,否则后续编号会错位/加载到已删除文件。
        files = _history_files()
        if not files:
            sys.stdout.write("(无历史)\n"); sys.stdout.flush()
            return True
        num = (_raw or "").strip()
        if not num:
            num = "1"                              # 回车 = 1 = 最新一条(索引 0)
        if not num.isdigit() or not (1 <= int(num) <= len(files)):
            sys.stdout.write("请选择正确的编号\n"); sys.stdout.flush()
            return True
        path = files[int(num) - 1][1]
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                data = _json.load(f)
            msgs = data if isinstance(data, list) else data.get("messages") or []
            if not isinstance(msgs, list) or not msgs:
                raise ValueError("empty")
        except Exception:
            sys.stdout.write("\033[1;31m❌ 历史文件格式错误或为空: %s\033[0m\n" % path)
            sys.stdout.flush()
            return True
        # 历史可能来自旧版本/崩溃现场:先清理孤儿 tool 及缺失结果的 tool_calls,
        # 否则带着不完整配对进下一轮请求会被网关 400(旧 bash get_history 有这一步)。
        try:
            from wchat_py import history as _hist
            msgs = _hist.drop_orphan_tools(_json.dumps(msgs, ensure_ascii=False))
        except Exception:
            pass
        # 始终刷新 system(技能/MCP 清单可能是旧的)
        from wchat_py.cli import _system_prompt_text
        _sys = {"role": "system", "content": _system_prompt_text()}
        if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
            msgs = [_sys] + msgs[1:]
        else:
            msgs = [_sys] + msgs
        sess.messages_json = _json.dumps(msgs, ensure_ascii=False)
        sess.msg_count = len(msgs)
        sess.chat_title = os.path.basename(path)
        os.environ["WCHAT_CHAT_TITLE"] = sess.chat_title
        # 换了一份对话 = 上一次请求的 usage 已经**不属于**当前上下文,必须清掉:
        # 否则 `/u` 与底栏会把旧对话的 prompt_tokens 当成这份历史的用量(数字看着像真的,其实张冠李戴)。
        # 清成 0 后两边都退回"字节粗算",这才是这份历史的真实估算。
        sess.last_prompt_tokens = 0
        sess.last_cached_tokens = 0
        sess.last_image_tokens = 0
        for _k in ("WCHAT_LAST_PROMPT_TOKENS", "WCHAT_LAST_CACHED_TOKENS",
                   "WCHAT_LAST_IMAGE_TOKENS", "WCHAT_LAST_COMPLETION_TOKENS",
                   "WCHAT_LAST_USAGE_SEEN"):
            os.environ.pop(_k, None)
        # 历史文档里的 model/thinking 是**当时那份对话的快照**,不是配置。
        # 配置的真源是 ~/.ct/config(以及当下环境的 BASE_URL/WCHAT_API_KEY)。两者混用会直接报错:
        # 实测复现:mimo 环境下 `/l` 载入一份 deepseek 历史 → WCHAT_MODEL 被改成 deepseek-flash,
        # 而 BASE_URL 仍是 mimo 的 → 下一次请求必然 400(模型名不属于该厂商)。
        # 旧格式历史(history.pack 写的)带 model 字段,用户历史库里实测有 8/53 份是这种。
        # 所以这里**只恢复对话,不恢复配置**:读出来只为给一句信息提示,绝不写环境/会话字段。
        _h_model = ""
        _h_think = ""
        if isinstance(data, dict):
            _h_model = str(data.get("model") or "").strip()
            _th = data.get("thinking")
            if isinstance(_th, dict):
                _th = _th.get("type")
            if _th in ("enabled", "disabled"):
                _h_think = _th
        try:
            from wchat_py.cli import _reset_image_refs
            _reset_image_refs()
        except Exception:
            pass
        # 历史里的图**不随历史保存**(只存 [[IMGREF:x]] 标记,存 base64 会让文件涨到几十 MB),
        # 而图本体是进程内存里的 data URL —— 加载后必然"看不见了"。必须当场说清楚,
        # 否则用户以为模型还看得见图(文档 §十六 F-3:回收/失效必须自己说出口)。
        try:
            from wchat_py import imgstate as _ist
            _n_img = _ist.count_history_refs(msgs)
            if _n_img:
                _img_note = ("🖼 这份历史含 %d 张图片;**图本体不随历史保存**(只留引用标记,"
                             "否则历史文件会涨到几十 MB)。模型需要时会自己重新读取原路径,"
                             "上一轮里都写着路径。" % _n_img)
            else:
                _img_note = ""
        except Exception:
            _img_note = ""
        _switch = "切换到 %s(共 %d 条消息)" % (path, len(msgs))
        # 模型/思考若与当前不同,**只提示不切换**(见上面那段注释:切了就会用 A 家的模型名打 B 家端点)。
        # 提示拼进抬头:非 TUI 直接打到 stdout;TUI 由 _mount_history 拆成"首行粗体 + 其余暗色",
        # 这样 -simplest(丢弃 stdout)下也看得见。
        _cur_model = (os.environ.get("WCHAT_MODEL") or os.environ.get("FLASH_MODEL") or "")
        _cur_think = os.environ.get("WCHAT_THINKING") or "enabled"
        _notes = []
        if _h_model and _cur_model and _h_model != _cur_model:
            _notes.append("ℹ 该历史产生于 %s;当前模型 %s —— 模型/厂商配置不随历史切换"
                          % (_h_model, _cur_model))
        if _h_think and _h_think != _cur_think:
            _notes.append("ℹ 该历史的思考档为 %s;当前为 %s(未改动)" % (_h_think, _cur_think))
        if _img_note:
            _notes.append(_img_note)
        if _notes:
            _switch = _switch + "\n" + "\n".join(_notes)
        # TUI 有 history hook 时由它原生渲染(含抬头);此时不往 shim 打清屏/切换行(会被原生清屏覆盖)。
        _has_hist_hook = False
        try:
            from wchat_py.render import history_hook
            _has_hist_hook = history_hook() is not None
        except Exception:
            pass
        if not _has_hist_hook:
            sys.stdout.write("\033[H\033[2J")
            sys.stdout.write(_switch + "\n\n")
            sys.stdout.flush()
        _render_history(msgs, header=_switch)
        return True
    if action == "compact":
        try:
            from wchat_py import compact_run
            compact_run.compact(sess, auto=False)
        except Exception as e:
            sys.stdout.write("压缩失败: %s\n" % e)
            sys.stdout.flush()
        return True
    if action == "show_msgs":
        from wchat_py.cli import inp_msg
        from wchat_py.session import Session
        inp_msg(sess.messages_json)
        return True
    if action == "save_history":
        from wchat_py.session import save_history
        d = os.environ.get("WCHAT_HISTORY_DIR", "")
        if not d:
            sys.stdout.write("⚠️ 未设置 WCHAT_HISTORY_DIR,未保存\n")
            return True
        from wchat_py.cli import _gen_title
        title = os.environ.get("WCHAT_CHAT_TITLE", "") or _gen_title(sess.messages_json)
        # 名字交给 save_history 统一清洗(标题里的 .json 必须剥,否则 xxx.json.json)
        name = os.environ.get("WCHAT_HISTORY_NAME") or title
        path = save_history(d, sess.messages_json, name, title)
        sys.stdout.write("✅ 已保存: %s\n" % path)
        return True
    if action == "model_status":
        from wchat_py.cli import inp_msg
        from wchat_py.session import Session, model_status_lines
        for ln in model_status_lines(sess):
            inp_msg(ln)
        return True
    if action == "deprecated_sf":
        # `-sf` 已并入 `-tf`(2026-12:同一件事不要两个开关)。这里必须**明说**:
        # 静默把它当正文发给模型,用户会以为开关生效了,实际是把这串字发出去问了一遍。
        from wchat_py.cli import inp_msg
        inp_msg("⚠ -sf 已并入 -tf(-tf=2 展开 / -tf=1 折叠 / -tf=0 极简),本次未执行")
        return True
    if action == "think_full":
        # 会话内切换展示档位(渲染层每次调用都读 env,所以立刻生效):
        # 0=极简(隐藏思考/工具) 1=两行+折叠 2=整段+展开。
        from wchat_py.cli import inp_msg
        from wchat_py.render import set_tf_mode
        _m = set_tf_mode(arg or "2")
        if _m is None:
            inp_msg("用法: -tf=0 极简(隐藏思考与工具,只留正文+状态行) / -tf=1 思考两行+shell折叠 / "
                    "-tf=2 思考整段+shell展开 ;也接受 on(=2)/off(=1)")
        elif _m == 0:
            inp_msg("✅ 已切到极简(-tf=0):隐藏思考与工具调用,只展示模型正文 + 状态行")
        elif _m == 1:
            inp_msg("✅ 已切到 off(-tf=1):思考两行(▸ + 首行,其余省略)· shell 输出只留收尾行")
        else:
            inp_msg("✅ 已切到 on(-tf=2):思考整段展示 · shell 输出展开多行")
        return True
    if action == "model_group_pick":
        # 非 TUI 兜底:这里只给指引,绝不能把 `/stg` 当正文发给模型(那才是真坑)。
        from wchat_py.cli import inp_msg
        from wchat_py import setup as _setup
        inp_msg("可用厂商: %s(当前: %s)。非 TUI 下用 `wchat model <名字>` 切换;"
                "TUI 里可点底栏「厂商」或直接敲 /stg。"
                % (" / ".join(_setup.model_groups()) or "(无)", _setup.active_group() or "?"))
        return True
    if action == "model_pick":
        from wchat_py.cli import inp_msg
        inp_msg("切换模型: /stp=pro · /stf=flash(默认) · /stt=开思考;"
                "TUI 里可点底栏「model」或直接敲 /stm。")
        return True
    if action == "model_group":
        # 会话内切换**厂商**(config 里的一组 @model):改文件 → 强制重载环境 → 同步活会话。
        # ⚠ 上下文 messages 一律不动(用户要求"会话上下文保留")。
        # 与 `wchat model <组名>`(cli 子命令)共用 setup._model_switch 同一套写盘:
        # 它负责 .bak 备份 / 权限 600 / 原子 replace,这里不重复实现。
        from wchat_py.cli import inp_msg
        from wchat_py import setup as _setup
        from wchat_py import runtime as _rt
        name = (arg or "").strip()
        groups = _setup.model_groups()
        if not name:
            inp_msg("可用厂商: %s(当前: %s)"
                    % (" / ".join(groups) or "(无)", _setup.active_group() or "?"))
            return True
        if name not in groups:
            inp_msg("⚠ 未知厂商: %s(可用: %s)" % (name, " / ".join(groups) or "(无)"))
            return True
        if name == _setup.active_group():
            inp_msg("已经是 %s,无需切换" % name)
            return True
        if _setup._model_switch(name, False) != 0:
            inp_msg("⚠ 切换厂商失败(见上方提示)")
            return True
        try:
            _rt.reload_ct_config()
        except Exception as e:
            # 文件已改、环境没跟上 —— 这种"半套配置"必须说出来并建议重开,
            # 否则继续发请求会打到旧厂商(不报错,只是默默用错家)。
            inp_msg("⚠ 配置已改写,但重载环境失败: %s。请重开 wchat 后再用。" % e)
            return True
        s = sess
        s.model = os.environ.get("WCHAT_MODEL", "")
        s.flash_model = os.environ.get("FLASH_MODEL", s.model)
        s.pro_model = os.environ.get("PRO_MODEL", s.flash_model)
        s.thinking = "enabled"
        s.web_provider = os.environ.get("WEB_SEARCH_PROVIDER", s.web_provider)
        inp_msg("✅ 已切换到厂商 %s(model=%s;对话上下文保留)"
                % (name, s.model or "?"))
        return True
    if action == "reasoning_effort":
        from wchat_py.cli import inp_msg
        from wchat_py.session import set_reasoning_effort, EFFORT_CHOICES
        _v = set_reasoning_effort(sess, arg)
        if _v is None:
            inp_msg("⚠ 未知思考强度: %r(可用: %s)"
                    % (arg, " / ".join(EFFORT_CHOICES)))
            return True
        os.environ["WCHAT_REASONING_EFFORT"] = _v
        if _v == "default":
            inp_msg("✅ 思考强度已设为 default(不发送 reasoning_effort,由厂商决定)")
        else:
            inp_msg("✅ 思考强度已设为 %s" % _v)
        return True
    if action in ("model_pro", "thinking_on", "model_flash", "thinking_off"):
        from wchat_py.cli import inp_msg
        from wchat_py.session import Session, set_pro, set_flash, thinking_on
        s = sess
        if action == "model_pro":
            _m = set_pro(s)
            os.environ["WCHAT_MODEL"] = _m
            inp_msg("✅ 已切换到 pro 模型 (%s)" % _m)
        elif action == "thinking_on":
            thinking_on(s)
            os.environ["WCHAT_THINKING"] = "enabled"
            inp_msg("✅ 已开启思考模式")
        elif action == "thinking_off":
            # 只关思考,**不动当前模型**(与 model_flash 的区别:那个会顺带把模型拉回 flash)。
            s.thinking = "disabled"
            os.environ["WCHAT_THINKING"] = "disabled"
            inp_msg("✅ 已关闭思考模式 (off)")
        else:
            _m = set_flash(s)
            os.environ["WCHAT_MODEL"] = _m
            os.environ["WCHAT_THINKING"] = "enabled"
            inp_msg("✅ 已恢复默认 (model=%s, thinking=enabled)" % _m)
        return True
    if action == "skill_save":
        import json as _json
        import re as _re
        from wchat_py.cli import _call_llm, inp_msg
        try:
            scope = _skill_save_scope(arg)
        except ValueError as _se:
            inp_msg("⚠️ %s" % _se)
            return True
        try:
            _msgs = _json.loads(sess.messages_json)
        except ValueError:
            _msgs = []
        if len(_msgs) <= 1:
            inp_msg("⚠️ 当前对话为空,没有可沉淀的经验")
            return True
        inp_msg("📦 正在从当前对话提炼技能…")
        _conv = []
        for _m in _msgs:
            _c = _m.get("content")
            if not isinstance(_c, str):
                _c = "[非文本内容]"
            _conv.append("%s: %s" % (_m.get("role"), _c))
        from wchat_py.cli import _skill_draft
        _d = _skill_draft("\n".join(_conv)) or {}
        _name = str(_d.get("name", "")).strip().lower()
        _name = _re.sub(r"[^a-z0-9-]+", "-", _name).strip("-")[:30]
        _desc = str(_d.get("description", "")).strip()
        _body = str(_d.get("body", "")).strip()
        if not _name or not _desc or not _body:
            inp_msg("⚠️ 技能提炼失败(模型未按 save_skill 工具提交草稿)")
            return True
        _desc = " ".join(_desc.split())
        from wchat_py import skill as _sk
        _label = _sk._SCOPE_LABEL.get(scope, scope)
        from wchat_py import render as _render
        inp_msg(_render.info_panel("技能草稿", [
            ("名称", _name),
            ("描述", _desc),
            ("作用域", "%s → %s" % (_label, _sk.skills_dir_for(scope))),
        ]).rstrip("\n"))
        inp_msg(_render.info_panel("正文", []).rstrip("\n"))
        inp_msg(_body)
        if sys.stdin.isatty():
            from wchat_py.render import confirm_block
            if not confirm_block("保存该技能", mark="技能 %s · %s" % (_name, _label),
                                 ask="是否保存", no_word="取消"):
                inp_msg("已取消")
                return True
        try:
            _path = _sk.save_user_skill(_name, _desc, _body, scope=scope)
            inp_msg("✅ 已保存%s技能: %s" % (_label, _path))
        except (OSError, ValueError) as _e:
            inp_msg("⚠️ 保存技能失败: %s" % _e)
        return True
    if action == "auto_on":
        from wchat_py.cli import inp_msg
        from wchat_py.session import enter_auto
        from wchat_py import auto_enable as _ae
        s = sess
        tier = arg or s.auto_mode or (s.auto_tiers[0] if s.auto_tiers else "")
        if tier not in s.auto_tiers:
            inp_msg("未知档位: %s(可选: %s)" % (tier, " ".join(s.auto_tiers)))
            return True
        os.environ["AUTO_MODE"] = tier
        os.environ["WCHAT_AUTO_MODE"] = tier
        if not _ae.enable(tier):
            os.environ.pop("AUTO_MODE", None)
            os.environ.pop("WCHAT_AUTO_MODE", None)
            return True
        enter_auto(s, tier)
        return True
    if action == "auto_off":
        from wchat_py.cli import inp_msg
        from wchat_py.runtime import _auto_summary
        from wchat_py.session import auto_off
        s = sess
        if not s.auto_mode:
            inp_msg("当前未开启 auto")
        else:
            _auto_summary()
            os.environ.pop("AUTO_MODE", None)
            os.environ.pop("WCHAT_AUTO_MODE", None)
            auto_off(s)
            inp_msg("✅ 已关闭 auto,恢复逐次人工确认")
        return True
    if action == "mcp_on":
        from wchat_py.cli import inp_msg
        from wchat_py import mcp_boot as _mb
        ok, msg = _mb.enable_now(arg or "", surface=False)
        inp_msg(("✅ " if ok else "⚠ ") + msg)
        if not ok:
            inp_msg("  mcp_* 工具本次会话不再提供;按上面那行恢复命令预热后重开会话。")
        return True
    if action == "mcp_off":
        from wchat_py.cli import inp_msg
        from wchat_py import mcp_boot as _mb
        _mb.turn_off()
        inp_msg("✅ 已关闭 MCP(mcp_* 工具已从模型视野移除;重开会话可恢复)")
        return True
    if action == "mcp_edit":
        from wchat_py.cli import inp_msg
        from wchat_py import mcp_cmd
        # 参数原样转给 mcp_cmd:会话内 "-mcp add foo --command npx" 与
        # 命令行 "wchat mcp add foo --command npx" 是**同一份**实现。
        rc = mcp_cmd.main(arg.split())
        if rc == 0:
            inp_msg("提示:清单变了,但当前会话的 MCP 连接还是旧的;"
                    "敲 -mcp 重新连接,或重开会话。")
        return True
    if action == "image":
        from wchat_py.cli import inp_msg
        from wchat_py.session import add_image
        if not arg:
            inp_msg("用法: -img <图片路径>")
        else:
            p = os.path.expanduser(arg.strip().strip("'\""))
            if not os.path.isfile(p):
                inp_msg("⚠ 图片不存在或无法读取: %s" % p)
            elif not _is_image(p):
                inp_msg("⚠ 不是支持的图片格式(仅 JPEG/PNG/GIF/WebP/BMP): %s" % p)
            else:
                _grant_read(p)
                add_image(sess, p)
                inp_msg("[图片] %s" % p)
        return True
    if action == "clear":
        sys.stdout.write("\033[H\033[2J")
        sys.stdout.flush()
        return True
    if action == "new_session":
        import json as _json
        from wchat_py.cli import inp_msg
        # master: messages=msg init + system_inject_all + chat_title="" + clear
        # 这里保留当前 system(已含技能/MCP 注入)作为新会话首条,清空其余消息与标题。
        try:
            _msgs = _json.loads(sess.messages_json or "[]")
        except ValueError:
            _msgs = []
        _sysmsg = (_msgs[0] if _msgs and _msgs[0].get("role") == "system"
                   else {"role": "system", "content": "You are a helpful assistant."})
        sess.messages_json = _json.dumps([_sysmsg], ensure_ascii=False)
        sess.msg_count = 1
        sess.chat_title = ""
        sess.last_prompt_tokens = 0
        sess.last_cached_tokens = 0
        sess.input_images = []
        try:
            from wchat_py.cli import _reset_image_refs
            _reset_image_refs()
        except Exception:
            pass
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        sys.stdout.write("\033[H\033[2J"); sys.stdout.flush()
        inp_msg("✅ 已开始新会话")
        return True
    # 兜底:目前 cmdline.classify 能产出的动作**全部**在 _default_meta 有分支
    # (外加 quit 由 TUI(app.exit)处理),所以这行实际是死代码。保留它作为安全网:
    # 将来给 classify 新增动作却忘了在这里补分支时,至少会大声说一句,而不是静默吞掉。
    sys.stdout.write("[元命令 %s] 无对应处理(若刚给 cmdline.classify 新增了动作,请在 _default_meta 补分支)\n"
                     % action)
    return True


_PLACE_IMG = "📋 [图片] "
_PLACE_FILE = "📋 [文件] "
_PLACE_SKIP = "📋 [跳过] "


def _autoread_limit():
    """Ctrl-F/@ 选中文件后"直接读进上下文"的上限(字节/字符)。超了退回按需 read_file。"""
    try:
        v = int(os.environ.get("FILE_AUTOREAD_MAX") or 32000)
        return v if v > 0 else 32000
    except ValueError:
        return 32000


def _autoread_block(p):
    """把用户选中的文件**直接读成一段可注入的文本**;读不了/太大就退回"给路径"。

    为什么默认直接读:用户从系统选择器里选中一个文件,直觉是"这个文件已经交给你了"。
    再让模型自己跑一轮 read_file,既慢又多一次往返,而且模型可能先猜错用途。
    上下文预算靠 `FILE_AUTOREAD_MAX` 兜底:超过上限**不**硬塞,而是退回"给路径 + 让它
    分页读",并在提示里写明总量与原因(否则模型不知道"为什么没给我内容")。

    文档(.pdf/.docx)在这里就可能触发一次转换(有 ~/.ct/cache/doc 缓存,第二次很快);
    转换失败/未装 markitdown 时把**失败说明直接注入** —— 比让模型再踩一次同样的坑强。
    """
    from wchat_py import docread
    lim = _autoread_limit()
    if docread.is_legacy_word(p):
        return "(用户选择了文件: %s)\n%s" % (p, docread.legacy_hint(p))
    if docread.is_doc(p):
        base = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
        st, text, _md = docread.convert(p, os.path.join(base, "cache", "doc"))
        if st != "ok":
            return "(用户选择了文件: %s)\n%s" % (p, text)
        if len(text) <= lim:
            return ("(用户通过 @ 选择了文件: %s(已自动转成 Markdown,%d 字符);"
                    "以下是它的内容:\n%s\n[文件内容结束] 无需再调用 read_file。)") % (
                        p, len(text), text)
        return ("(用户通过 @ 选择了文件: %s(已转成 Markdown,共 %d 字符,超过自动读取上限 %d)。"
                "请用 read_file 工具分页读取(可带 offset),不要凭猜测回答。)" % (
                    p, len(text), lim))
    try:
        with open(p, "rb") as f:
            data = f.read(lim + 1)
    except OSError as e:
        return "(用户选择了文件: %s,但读取失败: %s。请告知用户。)" % (p, _one_line_err(e))
    if len(data) > lim:
        return ("(用户通过 @ 选择了文件: %s(超过自动读取上限 %d 字节)。"
                "请用 read_file 工具分页读取(可带 offset),不要凭猜测回答。)" % (p, lim))
    text = data.decode("utf-8", "replace")
    return ("(用户通过 @ 选择了文件: %s;以下是它的内容:\n%s\n[文件内容结束] 无需再调用 read_file。)") % (
        p, text)


def _one_line_err(e):
    s = (str(e) or "").strip()
    return s.splitlines()[0] if s else repr(e)


def _placeholder_path(line, prefix):
    """从占位行取路径:只去掉行尾的零宽原子标记与行尾 \r,
    不用通用 strip()(会弄坏文件名首尾的合法空格),也不删路径中间的零宽字符。"""
    p = line[len(prefix):]
    if p.endswith("\r"):
        p = p[:-1]
    p = p.rstrip("\u200b")
    if p and not os.path.isfile(p):
        _alt = p.strip()
        if _alt and os.path.isfile(_alt):
            return _alt
    return p


def parse_placeholders_full(text):
    """把 Ctrl-F / 粘贴占位行解析成 (新文本, 图片路径列表, 警告列表)。

    与旧 `parse_placeholders` 的区别:
      · 非法/不存在的图片占位**必须被消费掉并产出警告**,不能原样漏给模型;
      · 文件占位不存在/不是文本同样给警告,不留原始占位行;
      · 只剥占位行尾的零宽标记,不破坏正文/路径里的其它字符。
    """
    imgs, out, warnings = [], [], []
    file_n = 0
    for line in (text or "").split("\n"):
        raw = line
        clean = line.rstrip("\u200b")
        if clean.startswith(_PLACE_IMG):
            p = _placeholder_path(line, _PLACE_IMG)
            if p and os.path.isfile(p) and _is_image(p):
                imgs.append(p)
                _grant_read(p)
                # 保留图片在正文中的位置:编号与缩略图栏顺序一致,供 session 层
                # 把【图N】替换成该图自己的 caption+IMGREF(避免图片说明全堆到末尾)。
                out.append("【图%d】" % len(imgs))
            else:
                why = "文件不存在" if not p or not os.path.isfile(p) else "不是支持的图片格式"
                warnings.append("图片未能附加: %s(%s)" % (p or "(空路径)", why))
            continue
        if clean.startswith(_PLACE_FILE):
            p = _placeholder_path(line, _PLACE_FILE)
            if p and os.path.isfile(p) and _is_text_file(p):
                _grant_read(p)
                # 直接给内容(小文件),大文件/转换失败退回"给路径 + 分页读"。见 _autoread_block。
                # 与图片【图N】同套:原位保留【文件N】编号,和输入框 📋 [文件N] 对得上。
                file_n += 1
                out.append("【文件%d】\n%s" % (file_n, _autoread_block(p)))
            else:
                why = "文件不存在" if not p or not os.path.isfile(p) else "不是支持的文本格式"
                warnings.append("文件未能附加: %s(%s)" % (p or "(空路径)", why))
            continue
        if clean.startswith(_PLACE_SKIP):
            p = _placeholder_path(line, _PLACE_SKIP)
            out.append("(用户尝试选择文件: %s,但该文件不是文本/图片格式,已被跳过。"
                       "请勿尝试读取;如需处理请告知用户先转换格式。)" % p)
            continue
        out.append(raw)
    return "\n".join(out), imgs, warnings


def parse_placeholders(text):
    """兼容旧接口:返回 (新文本, 图片路径列表);警告请用 `parse_placeholders_full`。"""
    t, imgs, _w = parse_placeholders_full(text)
    return t, imgs


def prepare_user_input(text):
    """TUI 队列/提交共用的用户输入准备结果(dict: text/images/warnings)。"""
    t, imgs, warns = parse_placeholders_full(text)
    return {"text": t, "images": imgs, "warnings": warns}


def paste_file_paths(text):
    """终端拖拽/粘贴进来的纯文件路径 → 真实绝对路径列表(非文件返回 [])。

    支持单文件/多文件(每行一个)、成对引号、file:// URI、WSL 下 Windows 盘符路径。
    只在**每一行都是现存绝对文件**时返回,普通文本永远按文本走,不误伤。"""
    if not text or not str(text).strip():
        return []
    from urllib.parse import unquote, urlparse
    out = []

    def _one(raw):
        s = str(raw or "").strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
            s = s[1:-1].strip()
        if not s:
            return ""
        if s.lower().startswith("file://"):
            try:
                u = urlparse(s)
                s = unquote(u.path or "")
            except Exception:
                return ""
        if ":" in s and len(s) >= 3 and s[1] == ":" and s[2] in ("\\", "/"):
            if _is_wsl_env():
                try:
                    s = _win_to_wsl_path(s)
                except Exception:
                    pass
        s = os.path.expanduser(s)
        if not os.path.isabs(s) or not os.path.isfile(s):
            return ""
        return s

    for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not ln.strip():
            continue
        p = _one(ln)
        if not p:
            return []
        out.append(p)
    return out


def _grant_read(path):
    """Ctrl-F 选中的文件视为"人已经点了它",记进授权账本(唯一写入口在 approve)。"""
    try:
        from wchat_py.approve import _grant_path
        _grant_path(path, "r")
    except Exception:
        pass


def session_text_handler(session, call_llm, run_tool, out=None, write_final=True, on_final=None,
                         on_abort=None, poll_queue=None, on_turn_done=None):
    """返回 on_text 处理器：正文 → orchestrate(Session, ...) → 输出最终文本。

    write_final=False 时不在末尾整段输出（正文已由 call_llm 的 on_text 流式画过）。
    on_final(r) 若给：编排结束后调用（用于关流箱 + markdown 渲染）。
    on_abort(exc) 若给：Ctrl+C 打断本轮时调用（收口流箱 + 提示"已保留"，exc 是 Aborted）；
    不给则打印与 master 同款但**保留**语义的提示。**打断不是错误**：本轮已完成的工具轮
    与临中断前流出的半截正文都保留在上下文里（不再整轮丢弃），用户补充后可直接接着跑。
    on_turn_done(session) 若给：**每答完一整轮**(orchestrate 正常返回,或被打断保留后)调用一次，
    用于后台保存历史(不能阻塞；实现里是起 daemon 线程)。异常一律吞掉，绝不影响主流程。
    Session 跨轮持久（messages 累积），这是 REPL 与 ask_ai 编排的接线点。
    """
    from wchat_py.session import orchestrate, Aborted
    out = out if out is not None else sys.stdout

    def _turn_done():
        if on_turn_done is not None:
            try:
                on_turn_done(session)
            except Exception:
                pass

    def handler(text):
        text, _imgs, _warns = parse_placeholders_full(text)
        for _w in _warns:
            try:
                out.write("⚠ %s\n" % _w)
                out.flush()
            except Exception:
                pass
        if _imgs:
            try:
                session.input_images.extend(_imgs)
            except Exception:
                pass
        if _warns and not _imgs and not (text or "").strip():
            return
        try:
            r = orchestrate(session, text, call_llm, run_tool, poll_queue=poll_queue)
        except Aborted as _ab:
            # 打断:先收口(on_abort 里旧交互路径会顺带生成标题),再保存(此时标题已就绪)。
            try:
                if on_abort is not None:
                    on_abort(_ab)
                else:
                    out.write("\n⏹ 已中断。本轮已完成的部分已保留 %d 条,可直接补充后继续(-q 可退出)\n\n"
                              % getattr(_ab, "kept_msgs", 0))
                    out.flush()
            finally:
                _turn_done()                  # 打断也保存:已保留的部分值得落盘
            return
        # **先最终渲染、再落盘**:on_final 里旧交互路径会调 _sync_runtime 顺带生成标题,
        # 这样保存时标题已就绪(用标题名),且生成标题的网络调用不会卡住最终渲染。
        # 纯 TUI 没有 on_final,标题改由 _save_turn 在后台线程里生成(见 cli.py)。
        try:
            if on_final is not None:
                on_final(r)
            elif write_final:
                out.write((r or "") + "\n")
        finally:
            _turn_done()                      # 每答完一整轮 → 后台保存(不阻塞)

    return handler


_IMG_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
# 文档:二进制,但 read_file 内部会转成 Markdown 再读。@ 选择时也必须放行,
# 否则会被下面的 \0 嗅探判成"非文本/跳过",模型就永远读不到 docx/pdf。
_DOC_EXTS = (".docx", ".pdf")
_TEXT_EXTS = (".txt", ".md", ".markdown", ".py", ".js", ".ts", ".json", ".yaml", ".yml",
              ".toml", ".ini", ".cfg", ".sh", ".bash", ".zsh", ".c", ".h", ".cpp", ".hpp",
              ".java", ".go", ".rs", ".rb", ".php", ".sql", ".html", ".css", ".xml", ".csv",
              ".log", ".conf", ".env", ".dockerfile", "makefile", ".gitignore")


def _is_image(p):
    return os.path.splitext(p)[1].lower() in _IMG_EXTS


def _is_text_file(p):
    ext = os.path.splitext(p)[1].lower()
    # 文档走转换通道:即使含 \0(docx 是 zip、pdf 是二进制)也放行,交给 read_file 转换。
    if ext in _DOC_EXTS:
        return os.path.isfile(p)
    try:
        with open(p, "rb") as f:
            chunk = f.read(4096)
        if b"\0" in chunk:
            return False
    except OSError:
        return False
    return ext in _TEXT_EXTS or os.path.basename(p).lower() in _TEXT_EXTS


def _is_wsl_env():
    """是否运行在 WSL 下:WSL_DISTRO_NAME 或 /proc/version 含 microsoft
    (与 clipimg._is_wsl 同一判据)。"""
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def _win_to_wsl_path(winpath):
    """把 Windows 路径转成 WSL 里可访问的 Linux 路径。

    为什么必须转:Ctrl-F 的选择器是 Windows 原生对话框(powershell.exe),
    返回的是 `C:\\Users\\...\\a.png`。WSL 里 `os.path.isfile()` 认不出这种盘符
    路径,于是被当成"选择被取消",占位行根本不进输入框 —— 现象就是"弹窗能选,
    选完输入框没有任何回显"。bash 旧实现用 `wslpath -u` 转,Python 版漏了这一步。

    优先 `wslpath -u`(能正确处理盘符、UNC 的 \\\\wsl.localhost\\ / \\\\wsl$\\);
    没有 wslpath 时退回手动盘符映射(C:\\foo -> /mnt/c/foo)。都失败则原样返回,
    交给调用方的 isfile 兜底判失败。"""
    if not winpath:
        return ""
    if shutil.which("wslpath"):
        try:
            r = subprocess.run(["wslpath", "-u", winpath], capture_output=True, text=True)
            out = (r.stdout or "").strip()
            if r.returncode == 0 and out:
                return out
        except OSError:
            pass
    m = re.match(r"^([A-Za-z]):[\\/]+(.*)$", winpath)
    if m:
        return "/mnt/%s/%s" % (m.group(1).lower(), m.group(2).replace("\\", "/"))
    return winpath


def _to_win_path(p):
    """把 WSL 里的 Linux 路径转成 Windows 侧可用的形式(`C:\\...` 或 UNC)。

    为什么需要:explorer.exe 与 WinForms 对话框的 InitialDirectory/SelectedPath
    **只认 Windows 路径**。把 `/home/wzk/x` 直接交给 explorer.exe,它不会报错,
    而是静默打开"此电脑"——用户看到的是"点了没反应/开错地方"。

    优先 `wslpath -w`(盘符与 `\\\\wsl.localhost\\` / `\\\\wsl$\\` UNC 都能正确给出);
    没有 wslpath 时退回手动盘符映射(`/mnt/c/foo` -> `C:\\foo`)。其它情况原样返回,
    由调用方判"转不出来"并如实报错。"""
    if not p:
        return ""
    if shutil.which("wslpath"):
        try:
            r = subprocess.run(["wslpath", "-w", p], capture_output=True, text=True)
            out = (r.stdout or "").strip()
            if r.returncode == 0 and out:
                return out
        except OSError:
            pass
    m = re.match(r"^/mnt/([A-Za-z])/(.*)$", p)
    if m:
        return "%s:\\%s" % (m.group(1).upper(), m.group(2).replace("/", "\\"))
    return p


# 三个 WSL 对话框共用的开场:UTF-8 输出、WinForms、一个 TopMost 属主窗体。
# 属主窗体不能省:WSLg 下没有它对话框会藏在终端后面,或被 ShowDialog 当成取消。
_PS_HEAD = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$o=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};")


def _ps_quote(s):
    """把文本变成 PowerShell 单引号字面量(`''` 表示一个 `'`)。
    不拼双引号:Windows 路径里的 `\\`、`$` 在双引号里会被 PowerShell 解释。"""
    return "'" + str(s).replace("'", "''") + "'"


def _powershell(script):
    """跑一段 PowerShell,返回 (ok, stdout 文本)。powershell.exe 缺失/非零退出 → ok=False。

    不设 timeout:对话框要等用户点,超时会把用户正在看的框杀掉
    (与下面 zenity/kdialog 路径的行为一致)。"""
    if not shutil.which("powershell.exe"):
        return False, ""
    try:
        p = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script],
                           capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if p.returncode != 0:
        return False, ""
    return True, (p.stdout or b"").decode("utf-8", "replace")


def _wsl_pick_files(multiselect=True, default_dir=None):
    """WSL:Windows 原生 OpenFileDialog(WinForms),返回选中的 **WSL 路径列表**。

    为什么必须是 Windows 对话框:wchat 在 WSL2 里是 Windows 机器上的一个 Linux 环境,
    用户要挑的文件几乎都在 Windows 侧(桌面/下载/图片),而 WSLg 的 zenity 是 Linux 的
    GTK 框——看不到盘符,也不是用户熟悉的那个"另存为/打开"框。

    返回契约(三态必须分清,调用方靠它决定要不要回退):
      选中 → ["/mnt/c/...", ...];用户取消 → [];powershell.exe 不可用/框起不来 → None。

    实测坑(bash 版 wsl_choose_file 的三条 + 本函数新增一条):
      1) 不能带 -NonInteractive:否则 ShowDialog 静默立即返回,框根本不弹;
      2) 必须传 TopMost 属主窗体(见 _PS_HEAD):否则 WSLg 下对话框藏在终端后面;
      3) 显式设 UTF-8 输出编码:否则中文路径按 GBK 回,isfile 全错;
      4) 多选读 `$f.FileNames`(`$f.FileName` 只给第一个);定位目录必须是 Windows 形式,
         所以 default_dir 先过 `_to_win_path`。
    """
    script = (_PS_HEAD +
              "$f=New-Object System.Windows.Forms.OpenFileDialog;"
              "$f.Title='选择文件';$f.Multiselect=" +
              ("$true" if multiselect else "$false") + ";")
    if default_dir:
        # 定位目录用 try/catch 包住:UNC(\\wsl.localhost\...)在个别 .NET 版本上
        # 赋给 InitialDirectory 会抛;抛了也不该让整个框起不来,退回默认位置即可。
        script += ("try{$f.InitialDirectory="
                   + _ps_quote(_to_win_path(os.path.expanduser(default_dir))) + "}catch{};")
    script += ("if($f.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK)"
               "{foreach($x in $f.FileNames){Write-Output $x}}")
    ok, out = _powershell(script)
    if not ok:
        return None
    paths = []
    for ln in out.replace("\r", "").splitlines():
        ln = ln.strip()
        if ln:
            paths.append(_win_to_wsl_path(ln))
    return paths


def _wsl_pick_file():
    """WSL:Windows 原生**单选框**(PTK 版 Ctrl-F 用),保留原有三态契约:
    "" = powershell.exe 不可用(调用方回退 zenity/kdialog);
    "CANCELLED" = 用户取消;否则是 WSL 路径。"""
    paths = _wsl_pick_files(multiselect=False)
    if paths is None:
        return ""
    return paths[0] if paths else "CANCELLED"


def _wsl_pick_dir(default_dir=None):
    """WSL:Windows 原生**选文件夹**框(WinForms FolderBrowserDialog)。
    返回 WSL 目录路径;用户取消 → "CANCELLED";
    powershell.exe 不可用/框起不来 → ""(调用方回退 WSLg 的 zenity/kdialog)。"""
    script = (_PS_HEAD +
              "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
              "$d.Description='选择工作目录';")
    if default_dir:
        # 同 OpenFileDialog:UNC 起始目录赋值失败只影响"从哪开始",不该让框不弹。
        script += ("try{$d.SelectedPath="
                   + _ps_quote(_to_win_path(os.path.expanduser(default_dir))) + "}catch{};")
    script += ("if($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK)"
               "{Write-Output $d.SelectedPath}")
    ok, out = _powershell(script)
    if not ok:
        return ""
    winpath = out.replace("\r", "").strip()
    if not winpath:
        return "CANCELLED"
    return _win_to_wsl_path(winpath)


def open_in_file_manager(path):
    """用**系统原生**文件管理器打开目录(用户点工作目录栏「在文件管理器打开」)。
    这是用户主动的 GUI 动作,不经过模型工具链,与硬墙无关。返回 (ok, msg)。

    平台分派:macOS `open` / 原生 Windows `explorer` / WSL2 `explorer.exe`
    (= Windows 资源管理器)/ 其余 Linux `xdg-open`。

    为什么 WSL2 必须单列一支:WSL2 里 sys.platform 是 "linux",旧代码一律走
    xdg-open —— 多数发行版没装 xdg-utils(报 `[Errno 2] ... 'xdg-open'`),
    装了也只会拉起 WSLg 的 Linux 文件管理器,不是用户要的 Windows 资源管理器。
    explorer.exe 只认 Windows 路径,所以先 `_to_win_path`(wslpath -w → UNC)。
    转不出来就如实报错,不要拿 Linux 路径喂它(那会静默打开"此电脑")。"""

    def _spawn(cmd):
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:
        wsl = _is_wsl_env()
    except Exception:
        wsl = False
    try:
        if sys.platform == "darwin":
            _spawn(["open", path])
            return True, "已打开"
        if sys.platform.startswith("win"):
            _spawn(["explorer", path])
            return True, "已打开"
        if wsl and shutil.which("explorer.exe"):
            win = _to_win_path(path)
            if win and (win.startswith("\\\\") or (len(win) > 1 and win[1] == ":")):
                _spawn(["explorer.exe", win])
                return True, "已打开"
            return False, "转不出 Windows 路径(需要 wslpath)"
        _spawn(["xdg-open", path])
        return True, "已打开"
    except Exception as e:
        return False, "打不开文件管理器(%s)" % e


def _pick_file():
    """Ctrl-F 文件选择器:用系统原生对话框(macOS AppleScript / Linux zenity|kdialog / WSL)。"""
    if sys.platform == "darwin":
        try:
            p = subprocess.run(
                ["osascript", "-e", "try", "-e", "POSIX path of (choose file)",
                 "-e", "on error", "-e", 'return "CANCELLED"', "-e", "end try"],
                capture_output=True, text=True)
            return (p.stdout or "").strip()
        except OSError:
            return ""
    if _is_wsl_env():
        _p = _wsl_pick_file()
        if _p:
            return _p
        # powershell.exe 不可用 -> 回退到 WSLg 图形环境的 zenity/kdialog(落到下面循环)
    for cmd in (["zenity", "--file-selection"], ["kdialog", "--getopenfilename"]):
        if shutil.which(cmd[0]):
            try:
                p = subprocess.run(cmd, capture_output=True, text=True)
                return (p.stdout or "").strip()
            except OSError:
                return ""
    return ""


def _pick_dir(default_dir=None):
    """原生「选文件夹」对话框(macOS AppleScript / WSL2 Windows 原生 / Linux zenity|kdialog)。
    返回目录绝对路径;取消/不可用返回 "CANCELLED" 或 ""。default_dir 为初始定位目录。

    WSL 下**先**弹 Windows 原生文件夹框:要切去的工作目录常在 Windows 侧(C:\\...),
    zenity 只看得见 Linux 文件系统;powershell.exe 不可用(interop 关掉)才回退 WSLg。"""
    if sys.platform == "darwin":
        # `on run argv` 把默认路径作为**参数**传入,避免 AppleScript 里拼字符串被引号/反斜杠打断。
        script = ("on run argv\n"
                  "  set p to item 1 of argv\n"
                  "  try\n"
                  "    set f to choose folder default location (POSIX file p)\n"
                  "    return POSIX path of f\n"
                  "  on error\n"
                  "    return \"CANCELLED\"\n"
                  "  end try\n"
                  "end run")
        args = ["osascript"]
        for _ln in script.splitlines():
            args += ["-e", _ln]
        args.append(os.path.expanduser(default_dir) if default_dir else os.path.expanduser("~"))
        try:
            p = subprocess.run(args, capture_output=True, text=True)
            return (p.stdout or "").strip()
        except OSError:
            return ""
    if _is_wsl_env():
        _d = _wsl_pick_dir(default_dir)
        if _d:
            return _d
        # powershell.exe 不可用 -> 回退 WSLg 图形环境的 zenity/kdialog(落到下面循环)
    for cmd in (["zenity", "--file-selection", "--directory"], ["kdialog", "--getexistingdirectory"]):
        if shutil.which(cmd[0]):
            _c = list(cmd)
            if default_dir:
                _c.append("--filename=" + os.path.expanduser(default_dir).rstrip("/") + "/")
            try:
                p = subprocess.run(_c, capture_output=True, text=True)
                return (p.stdout or "").strip()
            except OSError:
                return ""
    return ""


def _pick_files(default_dir=None):
    """原生「选文件」**多选**对话框(macOS / Linux zenity|kdialog / WSL2)。
    返回选中的文件绝对路径列表(取消/不可用返回 [])。
    多选是重点:用户要一次挑多个文件/图片;提交时 parse_placeholders 会逐行把它们各自
    解析成图片/文本/跳过(那条链路本就按行遍历,天然支持多个)。
    """

    def _clean(lst):
        return [x.strip() for x in lst if x and x.strip() and os.path.exists(x.strip())]

    if sys.platform == "darwin":
        # `choose file with multiple selections allowed` → 逐个 POISX 路径按行拼接返回。
        script = ("on run argv\n"
                  "  try\n"
                  "    set fs to choose file with multiple selections allowed\n"
                  "  on error\n"
                  "    return \"CANCELLED\"\n"
                  "  end try\n"
                  "  set out to \"\"\n"
                  "  repeat with f in fs\n"
                  "    set out to out & (POSIX path of f) & linefeed\n"
                  "  end repeat\n"
                  "  return out\n"
                  "end run")
        args = ["osascript"]
        for _ln in script.splitlines():
            args += ["-e", _ln]
        try:
            p = subprocess.run(args, capture_output=True, text=True)
            return _clean((p.stdout or "").splitlines())
        except OSError:
            return []
    # WSL2:**先**弹 Windows 原生多选框(用户要挑的多在 Windows 侧);
    # powershell.exe 不可用(interop 关掉)才回退 WSLg 的 zenity/kdialog。
    # 顺序是重点:v0.6.18 曾把 zenity 排前面,于是 WSL 里装了 zenity 的机器一律弹
    # Linux 的 GTK 框(用户实报:"这不是 windows 默认的文件管理器")。
    if _is_wsl_env():
        _ws = _wsl_pick_files(multiselect=True, default_dir=default_dir)
        if _ws is not None:
            return _clean(_ws)
    # Linux / WSLg 回退:zenity / kdialog 多选(以换行分隔,便于逐行取回)
    for cmd in (["zenity", "--file-selection", "--multiple", "--separator", "\n"],
                ["kdialog", "--getopenfilename", "--multiple", "--separate-output"]):
        if shutil.which(cmd[0]):
            try:
                p = subprocess.run(cmd, capture_output=True, text=True)
                return _clean((p.stdout or "").splitlines())
            except OSError:
                return []
    return []


def _file_placeholder(path):
    if _is_image(path):
        tag = "📋 [图片] "
    elif _is_text_file(path):
        tag = "📋 [文件] "
    else:
        tag = "📋 [跳过] "
    return tag + path + "\u200b"