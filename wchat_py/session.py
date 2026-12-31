#!/usr/bin/env python3
"""会话状态对象 + `-u`(print_usage) 渲染（主循环/状态所有权起步）。

`Session` 收拢 print_usage 依赖的字段（消息计数、token/缓存/图片计数、上下文窗口/阈值、
auto 计数、图片观测/标定）。`usage_lines(s)` 复刻 bash `print_usage` 的每行文案（不含 `│ `
前缀——由调用方用 inp_msg 加）。字段来源（env/config/文件）后续接；此处先保证**渲染逐字对齐**。
"""
import json
from dataclasses import dataclass, field
import os
import re
import sys
import threading
import time

EFFORT_CHOICES = ("default", "low", "medium", "high", "max")


def norm_effort(v):
    """思考强度归一:空/default → default;其余去空白转小写。"""
    s = str(v if v is not None else "").strip().lower()
    return s if s and s != "default" else "default"


@dataclass
class Session:
    messages_json: str = "[]"
    msg_count: int = 0
    last_prompt_tokens: int = 0
    last_cached_tokens: int = 0
    last_image_tokens: int = 0
    ctx_window: int = 0
    token_threshold: int = 0
    ctx_overflow_gate: int = 0
    img_prune_events: int = 0
    img_obs_unexpected: int = 0
    img_obs_tokens: int = 0
    img_ref_count: int = 0
    model: str = ""
    autocal: int = 1
    calib_count: int = 0
    thinking: str = "enabled"
    reasoning_effort: str = "default"   # default/low/medium/high/max;仅主对话生效
    think_full: str = ""          # 思考文本展示档位:1/on=整段,其余=两行(默认)
    web_provider: str = "none"
    web_timeout: int = 0
    chat_title: str = ""
    auto_mode: str = ""
    auto_approvals: int = 0
    auto_max: int = 200
    tool_round: int = 0
    max_tool_rounds: int = 250
    auto_ck_note: str = ""
    backup_count: int = 0
    audit_log: str = ""
    ro_count: int = 0
    rw_count: int = 0
    pro_model: str = ""
    flash_model: str = ""
    auto_tiers: list = field(default_factory=lambda: ["sandbox", "full", "read"])
    input_images: list = field(default_factory=list)
    vision_disabled: bool = False
    deny_streak: int = 0
    deny_streak_max: int = 3
    allow_ro: list = field(default_factory=list)
    allow_rw: list = field(default_factory=list)

    @classmethod
    def from_env(cls, env=None):
        """从环境构造状态（过渡期：bash/编排层把这些经 env 传出；全 Python 后改为进程内持有）。"""
        e = env if env is not None else os.environ

        def i(k, d=0):
            try:
                return int(e.get(k, d))
            except (TypeError, ValueError):
                return d

        return cls(
            messages_json=e.get("WCHAT_MESSAGES_JSON", "[]"),
            msg_count=i("WCHAT_MSG_COUNT", 0),
            last_prompt_tokens=i("WCHAT_LAST_PROMPT_TOKENS", 0),
            last_cached_tokens=i("WCHAT_LAST_CACHED_TOKENS", 0),
            last_image_tokens=i("WCHAT_LAST_IMAGE_TOKENS", 0),
            ctx_window=i("CTX_WINDOW", 0),
            token_threshold=i("TOKEN_THRESHOLD", 0),
            ctx_overflow_gate=i("CTX_OVERFLOW_GATE", 0),
            img_prune_events=i("IMG_PRUNE_EVENTS", 0),
            img_obs_unexpected=i("WCHAT_IMG_OBS_UNEXPECTED", 0),
            img_obs_tokens=i("WCHAT_IMG_OBS_TOKENS", 0),
            img_ref_count=i("WCHAT_IMG_REF_COUNT", 0),
            model=e.get("WCHAT_MODEL", ""),
            autocal=i("IMG_TOKENS_AUTOCAL", 1),
            calib_count=i("WCHAT_CALIB_COUNT", 0),
            thinking=e.get("WCHAT_THINKING", "enabled"),
            reasoning_effort=norm_effort(e.get("WCHAT_REASONING_EFFORT", "default")),
            think_full=e.get("WCHAT_THINK_FULL", ""),
            web_provider=e.get("WEB_SEARCH_PROVIDER", "none"),
            web_timeout=i("WEB_SEARCH_TIMEOUT", 0),
            chat_title=e.get("WCHAT_CHAT_TITLE", ""),
            auto_mode=e.get("WCHAT_AUTO_MODE", ""),
            auto_approvals=i("WCHAT_AUTO_APPROVALS", 0),
            auto_max=i("AUTO_MAX_APPROVALS", 200),
            tool_round=i("WCHAT_TOOL_ROUND", 0),
            max_tool_rounds=i("MAX_TOOL_ROUNDS", 250),
            auto_ck_note=e.get("WCHAT_AUTO_CK_NOTE", ""),
            backup_count=i("WCHAT_BACKUP_COUNT", 0),
            audit_log=e.get("WCHAT_AUDIT_LOG", ""),
            ro_count=i("WCHAT_RO_COUNT", 0),
            rw_count=i("WCHAT_RW_COUNT", 0),
            pro_model=e.get("PRO_MODEL", ""),
            flash_model=e.get("FLASH_MODEL", ""),
            auto_tiers=(e.get("AUTO_TIERS", "").split() or ["sandbox", "full", "read"]),
            deny_streak_max=i("AUTO_DENY_STREAK", 3),
            allow_ro=e.get("WCHAT_ALLOW_RO", "").split(),
            allow_rw=e.get("WCHAT_ALLOW_RW", "").split(),
        )


def history_list(history_dir):
    """列出已存历史文件（`~/.ct/history/*.json` 的 basename，排序）。

    状态所有权起步：把 bash `-l` 里 `ls $HISTORY_DIR` 的部分搬成纯函数，便于单测/复用。
    """
    if not history_dir:
        return []
    try:
        names = os.listdir(history_dir)
    except OSError:
        return []
    return sorted(n for n in names if n.endswith(".json"))


def current_history_filename():
    """当前会话正在使用/会写入的历史文件名(带 .json);无则空串。

    已载入历史时 WCHAT_CHAT_TITLE 就是实际磁盘文件名(可能带空格等非标题字符):
    以 `.json` 结尾时按 basename 原样保护;否则按保存规则清洗补 `.json`。
    """
    t = (os.environ.get("WCHAT_HISTORY_NAME")
         or os.environ.get("WCHAT_CHAT_TITLE") or "").strip()
    if not t:
        return ""
    if t.lower().endswith(".json"):
        return os.path.basename(t)      # /l 载入后 WCHAT_CHAT_TITLE 就是磁盘 basename
    return history_name(t)              # 生成标题:与 save_history 同一清洗规则


def trash_history(history_dir, filename):
    """把一条历史文件移入 `<history_dir>/.trash/`(可恢复)。返回 (ok, 目标路径或原因)。

    只接受历史目录下的裸 .json 文件名;拒绝删除当前会话正在使用的历史文件 ——
    否则下一轮自动保存会把同名文件重新建出来,用户会以为"删不掉"。
    """
    if not history_dir:
        return False, "未配置历史目录"
    raw = str(filename or "")
    name = os.path.basename(raw)
    if not name or name != raw or not name.lower().endswith(".json") or name.startswith("."):
        return False, "不是合法的历史文件名"
    try:
        raw_t = (os.environ.get("WCHAT_HISTORY_NAME")
                 or os.environ.get("WCHAT_CHAT_TITLE") or "").strip()
        protected = {current_history_filename()}
        if raw_t:
            protected.add(history_name(raw_t))          # 下次保存会写入的名字
            if raw_t.lower().endswith(".json"):
                protected.add(os.path.basename(raw_t))  # 手工命名/已载入的实际文件名
        if name in protected:
            return False, "当前正在使用的历史记录不能删除"
    except Exception:
        pass
    src = os.path.join(history_dir, name)
    try:
        if not os.path.lexists(src) or os.path.isdir(src):
            return False, "历史文件已不存在"
        trash = os.path.join(history_dir, ".trash")
        os.makedirs(trash, exist_ok=True)
        try:
            os.chmod(trash, 0o700)
        except OSError:
            pass
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dst = os.path.join(trash, "%s_%s" % (stamp, name))
        n = 1
        while os.path.lexists(dst):
            dst = os.path.join(trash, "%s-%d_%s" % (stamp, n, name))
            n += 1
        os.replace(src, dst)
        return True, dst
    except OSError as e:
        return False, "移到 .trash 失败: %s" % e


def messages_list(messages_json):
    try:
        v = json.loads(messages_json) if messages_json else []
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _sanitize_name(s):
    """标题 → 合法文件名片段(复刻 master save_history 的清洗顺序)。

    末尾 `.json` 必须剥掉,这是用户实测的 bug 来源:加载历史时
    `chat_title = basename(path)`,本身就带着 `.json`;保存时再拼一个就成
    `xxx.json.json`(反复加载→保存会一路叠下去)。
    """
    import re
    name = (s or "").strip()
    name = "".join("_" if c.isspace() else c for c in name)
    name = re.sub(r'[\\/:*?"<>|]', "", name)
    while name.lower().endswith(".json"):
        name = name[:-5]
    return name or "chat"


def history_name(title):
    """标题 → 历史文件名(带且仅带一个 .json)。"""
    return _sanitize_name(title) + ".json"


def save_history(history_dir, messages_json, name, title=""):
    """把当前 messages 存成历史文档（原子写，经 msgstore.save_doc）。返回落盘路径。

    name/title 任给其一即可:name(WCHAT_HISTORY_NAME)优先,否则用 title;
    无论哪来源都过 `_sanitize_name`,保证落盘名只有一个 `.json` 后缀。

    存盘前先剥 `system` 里的注入段(技能清单 / 项目记忆索引):它们是**每次会话按当时
    磁盘状态重建**的实时内容,跟着存档走只会留一份过期副本(实测技能清单 9 条约 1.6KB)。
    加载历史时 `system` 本来就会被整体重建,所以剥掉不丢信息。剥离口在
    `history.strip_injected`,与 bash 存盘路(`history pack`)共用,避免两条路剥法漂移。
    """
    from wchat_py import msgstore
    from wchat_py import history as _hist
    name = history_name(name or title)
    path = os.path.join(history_dir, name)
    msgs = messages_list(messages_json)
    try:
        from wchat_py.skill import SKILLS_MARK
        from wchat_py.memory import MEMORY_MARK
        _marks = (SKILLS_MARK, MEMORY_MARK)
    except Exception:            # 组件缺失时宁可少剥,也不能存不下来
        _marks = ()
    _hist.strip_injected(msgs, _marks)
    msgstore.save_doc(path, {"messages": msgs, "title": title})
    return path


def _current_title(session):
    """当前对话标题:优先 env(WCHAT_CHAT_TITLE,加载历史/已生成时会写),再看会话字段。"""
    return os.environ.get("WCHAT_CHAT_TITLE", "") or getattr(session, "chat_title", "")


def ensure_title(session, gen_title):
    """返回当前标题;没有就调一次模型生成并写回会话/env(每会话只生成一次)。

    gen_title(msgs_json)->str 是标题生成器(通常 cli._gen_title)。生成失败(空)不写回,
    返回 "";若生成器返回兜底名(如 "未命名对话")会照常写回 —— 避免每轮重复烧全量输入
    (见 cli._gen_title 注释里那次实测:"4 轮对话白烧 4 次全量输入")。
    """
    t = _current_title(session)
    if t:
        return t
    try:
        t = gen_title(session.messages_json)
    except Exception:
        t = ""
    if t:
        session.chat_title = t
        os.environ["WCHAT_CHAT_TITLE"] = t
    return t or ""


def resolve_hist_name(session, epoch_name, gen_title, fallback="未命名对话"):
    """按当时已知标题解析落盘名;返回 (name, meaningful)。

    优先级:WCHAT_HISTORY_NAME 显式 → 已有标题(非兜底名) → epoch 兜底名。
    meaningful=False 表示只有 epoch 兜底名(没有可用标题),用于区分"真标题"与"仅防撞名"。
    """
    explicit = os.environ.get("WCHAT_HISTORY_NAME", "")
    if explicit:
        return explicit, True
    t = ensure_title(session, gen_title)
    if t and t != fallback:
        return t, True
    return epoch_name, False


def save_history_sync(session, history_dir, epoch_name, gen_title):
    """退出兜底:确保标题、按标题解析名字、同步落盘。返回落盘路径(目录为空返回 '')。"""
    if not history_dir:
        return ""
    name, _ = resolve_hist_name(session, epoch_name, gen_title)
    return save_history(history_dir, session.messages_json, name, _current_title(session))


class HistorySaver:
    """**每轮后台落盘**的历史保存器(不阻塞主线程)。

    改动背景(2026-11 用户要求):以前只在 `-q` 退出时(询问后)保存一次;终端突然关闭/崩溃/
    误关会话,很长的上下文就全丢了。现改为:**模型每答完一整轮就保存一次**(后台线程写盘),
    且退出时不再询问、一律保存。同一会话**始终写同一个文件**(名字按当时标题解析、会话内稳定),
    每轮覆盖;退出时再同步保存一次兜底(顺带用语义标题更新 title)。

    - `save_async(json, name=None)`:起 daemon 线程写盘,立即返回,不阻塞 UI。内容+名字都没变则跳过。
    - `save(json, name=None)`:同步写(退出兜底)。
    - `name` 不传时用构造时的固定名;传了就用传的 —— 用于"落盘名按当时标题解析"
      (见本模块 `resolve_hist_name`;`save_turn` 已封装"确保标题→解析名字→后台保存")。
    - `WCHAT_FORGET=1`(单轮/-st 等)或消息数 ≤1(只有 system)时跳过。
    """

    def __init__(self, history_dir, name, title=""):
        self._dir = history_dir or ""
        self._name = name or ""
        self._title = title or ""
        self._lock = threading.Lock()
        self._last = None                      # 上次已保存的 messages_json(去重)
        self._last_name = None                 # 上次落盘用的 name(去重;name 变了要重写)
        self._threads = []

    def set_title(self, title):
        self._title = title or ""

    def save_turn(self, session, gen_title):
        """每轮结束:确保标题→按标题解析名字→后台保存(不阻塞)。"""
        name, _ = resolve_hist_name(session, self._name, gen_title)
        self.set_title(_current_title(session))
        self.save_async(session.messages_json, name)

    def _skip(self, messages_json, name=None):
        name = name or self._name
        if not self._dir or not name:
            return True
        if os.environ.get("WCHAT_FORGET") == "1":
            return True
        try:
            if len(json.loads(messages_json or "[]")) <= 1:
                return True
        except Exception:
            pass
        return False

    def save(self, messages_json, name=None):
        """同步保存(退出兜底)。返回落盘路径,跳过/失败返回 ''。"""
        name = name or self._name
        if self._skip(messages_json, name):
            return ""
        with self._lock:
            try:
                p = save_history(self._dir, messages_json, name, self._title)
                self._last = messages_json
                self._last_name = name
                return p
            except Exception:
                return ""

    def save_async(self, messages_json, name=None):
        """后台线程保存(每轮结束用),不阻塞;内容+落盘名都未变则跳过。"""
        name = name or self._name
        if self._skip(messages_json, name):
            return
        if messages_json == self._last and name == self._last_name:
            return
        snap = messages_json

        def _work():
            with self._lock:
                if snap == self._last and name == self._last_name:
                    return
                try:
                    save_history(self._dir, snap, name, self._title)
                    self._last = snap
                    self._last_name = name
                except Exception:
                    pass

        self._threads = [t for t in self._threads if t.is_alive()]   # 清掉已结束的引用
        t = threading.Thread(target=_work, daemon=True)
        self._threads.append(t)
        t.start()


def compact_status(s):
    """返回 (cur, threshold, due)。cur 用 last_prompt_tokens，无则按字节粗算(同 -u)。"""
    est = len((s.messages_json or "").encode("utf-8")) * 2 // 5
    cur = s.last_prompt_tokens if s.last_prompt_tokens > 0 else est
    from wchat_py import compaction
    due = bool(s.token_threshold > 0 and compaction.due(cur, s.token_threshold))
    return cur, s.token_threshold, due


def model_status_lines(s):
    """复刻 bash `-md` 的模型状态行（不含 `│ ` 前缀）。"""
    from wchat_py.render import tf_mode as _tf_mode
    from wchat_py import render as _render
    _m = _tf_mode()
    _disp = {0: "极简（隐藏思考/工具，只留正文+状态行）",
             1: "两行+折叠（▸+首行 / shell 收尾行）",
             2: "整段+展开（-tf=on）"}.get(_m, "极简（隐藏思考/工具）")
    rows = [
        ("模型", s.model or "?"),
        ("思考", s.thinking),
        ("展示档位", _disp),
        ("联网搜索", "%s（超时 %ss）" % (s.web_provider or "none", s.web_timeout)),
        ("压缩阈值", "%d tokens" % s.token_threshold),
        ("标题", s.chat_title or "（空）"),
    ]
    _mem_line = _memory_status()
    if _mem_line:
        rows.append(("记忆", _mem_line.split(": ", 1)[-1]))
    if s.auto_mode:
        rows.append(("auto", "%s 档 · 已自动放行 %d/%d 次 · 本轮工具 %d/%d 轮"
                           % (s.auto_mode, s.auto_approvals, s.auto_max,
                              s.tool_round, s.max_tool_rounds)))
        rows.append(("回滚点", "%s · 备份 %d 份 · 审计 %s"
                            % (s.auto_ck_note or "无", s.backup_count, s.audit_log)))
        rows.append(("越界名单", "只读 %d 项 / 可写 %d 项 · -noauto 关闭"
                              % (s.ro_count, s.rw_count)))
    else:
        rows.append(("auto", "关闭（权限逐次人工确认）"))
    return _render.info_panel("会话状态", rows).rstrip("\n").split("\n")


def _memory_status():
    """`-md` 用:有记忆就返回一行人话,没有返回空串(不占行)。"""
    try:
        from wchat_py import memory as _mem
        st = _mem.index_stats()
        if not st["count"]:
            return ""
        return "记忆: %d 条 · %s" % (st["count"], _mem.project_dir())
    except Exception:
        return ""


def set_pro(s):
    s.model = s.pro_model or s.model
    return s.model


def set_flash(s):
    s.model = s.flash_model or s.model
    s.thinking = "enabled"
    return s.model


def thinking_on(s):
    s.thinking = "enabled"
    return s.thinking


def set_reasoning_effort(s, value):
    """设会话思考强度;只接受 default/low/medium/high/max,非法返回 None(不改)。"""
    v = norm_effort(value)
    if v not in EFFORT_CHOICES:
        return None
    s.reasoning_effort = v
    return v


def set_auto(s, tier):
    if tier not in s.auto_tiers:
        return None
    s.auto_mode = tier
    return tier


def auto_off(s):
    was = s.auto_mode
    s.auto_mode = ""
    return was


def add_image(s, path):
    s.input_images.append(path)
    return len(s.input_images)


class Aborted(Exception):
    """用户 Ctrl+C 打断本轮输出(Ctrl+C 打断本轮,回输入框等补充)。

    **保留语义**(现状):本轮**已完成的工具轮不丢弃**、已流出但尚未落库的半截正文也保留,
    只是这一轮没跑完。理由:中断大多发生在"想补充一句"时,而前面几轮工具读进来的长上下文
    (文件正文、命令输出)若丢掉,下一句重发就得**再跑一遍工具、再付一次全量输入**,白烧 token。

    携带字段:
      · text      —— 中止时已流出、但还没写进 messages 的半截正文(由 cli._call_llm 附上);
      · tool_calls—— 中止时的半截工具调用(**绝不落库**,孤儿 tool_calls 会让下一轮 400);
      · kept_msgs —— 由 orchestrate 回填:本次保留了多少条消息(供上层提示"保留了什么")。
    """

    def __init__(self, text="", tool_calls=None):
        super().__init__("aborted")
        self.text = text or ""
        self.tool_calls = tool_calls or []
        self.kept_msgs = 0


def orchestrate_turn(session, content, llm):
    """一轮对话的编排骨架（不含流式/工具；llm(messages)->text 可注入）。

    messages 归属 Session：追加 user → 调 llm → 追加 assistant → 回写 messages_json/msg_count。
    返回 assistant 文本。多轮调用即累积上下文——这是 ask_ai 编排的最小可测内核。
    """
    msgs = messages_list(session.messages_json)
    msgs.append({"role": "user", "content": content})
    text = llm(msgs)
    msgs.append({"role": "assistant", "content": text})
    session.messages_json = json.dumps(msgs, ensure_ascii=False)
    session.msg_count = len(msgs)
    return text


def _data_url(path):
    import base64
    import mimetypes
    mt = mimetypes.guess_type(path)[0] or "application/octet-stream"
    try:
        with open(path, "rb") as f:
            return "data:%s;base64,%s" % (mt, base64.b64encode(f.read()).decode())
    except OSError:
        return path


PENDING_PREFIX = "【用户在等待你时补充了以下信息,请在继续完成当前任务的同时一并考虑】"


def _user_image_caption(path):
    """用户附图 caption:保留路径(回收后唯一重看抓手)+ 条件式指引。
    不禁止局部放大:小字看不清时允许用 read_image 的 region 参数裁剪原图查看,只避免重复读整图。"""
    return ("用户粘贴的图片: %s（这张图已随本条消息附上:你现在看得到画面就直接作答,"
            "不要重复读取整张图;局部小字如需放大可调用 read_image 的 region 参数;"
            "看不到时(例如它已被回收)再调用本工具重看）" % path)


def _emit_dim(msg):
    try:
        from wchat_py.render import dim_after as _dim
        sys.stdout.write(" " + _dim(" ", msg) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _attach_user_images(content, image_paths, emit=True, start_index=0):
    """校验/加载/登记一批用户图片,返回 (带编号 caption+IMGREF 的文本, 成功数, 缩过数, 警告列表)。

    任何加载失败都**跳过该图**并返回警告,绝不把原路径当 data URL 注册(否则请求会带
    非法 image_url)。同时做批量硬上限检查,避免一次贴很多图把当前请求打爆。

    正文里的 `【图N】` 是 parse_placeholders_full 在**原占位行位置**留下的编号标记。
    这里把第 i 张图的 `【图i】` 原地替换成带相同编号的 caption+IMGREF 块,使：
      · 模型看到的图片顺序与正文【图N】编号一一对应(expand_refs 按出现顺序提取 IMGREF);
      · 每个问题旁边紧挨着自己引用的图说明,不再全部堆到消息末尾;
      · 直接塞 session.input_images、正文无标记的旧调用仍追加编号块,保持兼容。
    start_index 供 pending 多条消息合并时跨条全局编号,避免每条都从图1开始。
    """
    import os as _os
    if not image_paths:
        return content, 0, 0, []
    from wchat_py import img as _img
    from wchat_py import imgstate as _ist
    try:
        _maxside = int(_os.environ.get("IMG_INLINE_MAX_SIDE") or 2048)
    except ValueError:
        _maxside = 2048
    budget = _ist.env_int("IMG_LIVE_BUDGET_TOKENS", 6000)
    hard_toks = _ist.env_int("IMG_LIVE_HARD_TOKENS", 0)
    if hard_toks <= 0 and budget > 0:
        hard_toks = budget * 2
    max_bytes = _ist.env_int("IMG_LIVE_MAX_BYTES", 12 * 1024 * 1024)
    base_n, base_toks, base_bytes = _ist.live_stats()
    add_toks = add_bytes = 0
    warnings, orphan_blocks = [], []
    ok = shrunk = 0
    n = len(image_paths)
    content = "" if content is None else str(content)
    for li, _p in enumerate(image_paths):
        gnum = int(start_index or 0) + li + 1       # 面向模型的全局编号(图1/图2...)
        local_marker = "【图%d】" % (li + 1)        # parse 在单条文本里留下的局部标记
        def _put_block(block):
            nonlocal content
            if local_marker in content:
                content = content.replace(local_marker, block, 1)
            else:
                orphan_blocks.append(block)
        info = _img.load_image(_p, _maxside)
        if not info or not info.get("url"):
            why = (info or {}).get("error") or "无法读取图片"
            warnings.append("图片未能附加: %s(%s)" % (_p, why))
            _put_block("【图%d：图片未能附加 — %s（%s）】"
                       % (gnum, _os.path.basename(str(_p)) or str(_p), why))
            continue
        actual = int(info.get("actual_side") or 0)
        orig = int(info.get("orig_side") or 0)
        cost = _ist.est_tokens(actual)
        b64len = int(info.get("bytes") or len(info.get("url") or ""))
        if hard_toks > 0 and base_toks + add_toks + cost > hard_toks:
            why = "超出本会话图片预算(IMG_LIVE_HARD_TOKENS=%d),已跳过" % hard_toks
            warnings.append("图片未能附加: %s(%s)" % (_p, why))
            _put_block("【图%d：图片未能附加 — %s（%s）】"
                       % (gnum, _os.path.basename(str(_p)) or str(_p), why))
            continue
        if max_bytes > 0 and base_bytes + add_bytes + b64len > max_bytes:
            why = "超出本会话图片字节上限(IMG_LIVE_MAX_BYTES=%d),已跳过" % max_bytes
            warnings.append("图片未能附加: %s(%s)" % (_p, why))
            _put_block("【图%d：图片未能附加 — %s（%s）】"
                       % (gnum, _os.path.basename(str(_p)) or str(_p), why))
            continue
        if orig and actual and actual < orig:
            if emit:
                _emit_dim("⤷ %s 已缩到 %dpx(精度随之下调)" % (_os.path.basename(_p), actual))
            shrunk += 1
        ref = _ist.register_image_url(_p, info["url"], actual, src="user")
        _put_block("【图%d】\n%s\n[[IMGREF:%s]]"
                   % (gnum, _user_image_caption(_p), ref))
        add_toks += cost
        add_bytes += b64len
        ok += 1
    parts = []
    if content:
        parts.append(content)
    parts.extend(orphan_blocks)
    if emit and ok:
        _emit_dim("🖼 %d/%d 张原图已随本轮消息交给主模型(其中 %d 张已缩过)" % (ok, n, shrunk))
    return "\n".join(parts), ok, shrunk, warnings


def orchestrate(session, content, call_llm, run_tool, max_rounds=None, poll_queue=None):
    """带工具续发的一轮编排（llm/tool 可注入，便于离线自测配对）。

    max_rounds 缺省读 MAX_TOOL_ROUNDS(缺省 250,与 master 一致)；跑满说明模型陷入
    工具循环，会打印上限提示后结束本轮（而不是静默停下等人补“继续”）。

    `poll_queue`:可选的零参可调用,返回"用户在本轮运行期间补充的消息"列表(M4 边输出边输入)。
    在**每一个小轮边界**(即上一次工具调用/思考/正文输出之后、下一次 call_llm 之前,drain 一次)
    把累积的多条**合并成一条** `user` 消息注入,强前缀 `PENDING_PREFIX`(让模型"继续当前任务的同时
    一并考虑")。首个小轮(iteration 0)**不注入**——补充信息只能是"上一小轮输出之后"才插。
    纯问答(无工具、这一轮就是最终答案)没有下一个小轮 → 由调用方在整轮结束后作为下一轮发。
    """
    if max_rounds is None:
        try:
            max_rounds = int(os.environ.get("MAX_TOOL_ROUNDS") or 250)
        except ValueError:
            max_rounds = 250
    # 与 master 一致:轮次计数按"每次用户输入"复位(7894 行 tool_round=0)
    session.tool_round = 0
    session._retry_done = False   # 每轮最多自愈(压缩重发)一次
    # 轮边界:预算化回收(docs §三 M2"轮内不回收")——轮内回收会让本轮后面的请求
    # 反复断前缀缓存;只在一次完整对话开始前降到低水位。
    try:
        from wchat_py import imgstate as _ist
        _n_drop = len(_ist.reclaim("budget"))
        if _n_drop:
            print(" ♻ 已回收 %d 张较早的图片(预算/字节护栏),活图剩 %d 张"
                  % (_n_drop, _ist.live_stats()[0]))
    except Exception:
        pass
    _tried = -1          # 已经试过压缩的用量值(同一个值不重复试,见下面的注释)
    msgs = messages_list(session.messages_json)

    def _persist():
        """把当前循环里的完整 msgs 同步回 session(压缩/重试/异常/取消都必须基于它)。"""
        try:
            session.messages_json = json.dumps(msgs, ensure_ascii=False)
            session.msg_count = len(msgs)
        except Exception:
            pass

    _turn_img_base = 0          # 本轮已发布的图片编号基数(主消息 + 各轮 pending 连续递增)
    if session.input_images:
        _imgs_in = list(session.input_images)
        session.input_images = []
        _turn_img_base = len(_imgs_in)
        if getattr(session, "vision_disabled", False):
            for _p in _imgs_in:
                _emit_dim("⚠ 当前模型不支持图片输入,已跳过: %s" % _p)
            for _i in range(1, len(_imgs_in) + 1):
                content = str(content or "").replace(
                    "【图%d】" % _i, "【图%d：图片未发送（当前模型不支持图片输入）】" % _i, 1)
            content = (content + ("\n" if content else "") +
                       "(系统提示:当前模型不支持图片输入,已跳过 %d 张图片)" % len(_imgs_in))
        else:
            content, _ok_n, _sh_n, _warns = _attach_user_images(content, _imgs_in)
            for _w in _warns:
                _emit_dim("⚠ " + _w)
        msgs.append({"role": "user", "content": content})
    else:
        msgs.append({"role": "user", "content": content})

    def _file_marker_max(txt):
        try:
            _ns = [int(x) for x in re.findall(r"【文件(\d+)】", str(txt or ""))]
            return max(_ns) if _ns else 0
        except Exception:
            return 0

    _turn_file_base = _file_marker_max(content)

    def _renumber_pending_files(txt):
        nonlocal _turn_file_base
        _lm = _file_marker_max(txt)
        if not _lm:
            return txt
        _base = _turn_file_base
        txt = re.sub(r"【文件(\d+)】",
                     lambda m: "【文件%d】" % (_base + int(m.group(1))), txt)
        _turn_file_base = _base + _lm
        return txt
    _persist()
    text = ""
    hit_limit = True
    # 中断回滚点:用户消息已写入(与 master 一致,中断后用户那句保留),本轮之后
    # 追加的 assistant/tool 全部丢弃——否则半截正文配上半截 tool_calls 会污染下一轮
    # (孤儿 tool_calls 让网关 400)。
    _n_user = len(msgs)
    try:
        from wchat_py import looputil as _lu
        _compact_cap = _lu.compact_max_per_turn()
    except Exception:
        _compact_cap = 6
    _compact_n = 0
    for _r in range(max_rounds):
        # 主动压缩:最近一次请求带回的 usage 超阈值 → 本次请求前先摘要重写历史。
        #
        # ⚠ 必须读**最新**用量,不能只读 session.last_prompt_tokens:
        # 那个字段只在"一轮结束"时由 _sync_runtime 回填,一轮内部的工具循环里
        # 它一直是本轮开始时的旧值 —— 实测 6 次续发、每次 usage 都报 999999
        # (阈值 1000),压缩一次都不触发。master 在**每次续发前**都查一次
        # (wchat.sh tool_run_and_parse),这里对齐:env 里的值由 _consume_stream
        # 每次收到 usage 事件就写,是新鲜的。
        # `_tried` 记住"这个用量已经试过压缩了":压不动(消息还不够多/工具链过长)
        # 时不要每轮重试,等下一个 usage 事件带来新数值再说。
        try:
            from wchat_py import compaction as _cmp, compact_run as _cr
            try:
                _live = int(os.environ.get("WCHAT_LAST_PROMPT_TOKENS") or 0)
            except (TypeError, ValueError):
                _live = 0
            _cur = max(_live, int(session.last_prompt_tokens or 0))
            if _cur > 0 and _cur != _tried:
                session.last_prompt_tokens = _cur     # 让 compact 的提示语也看到真值
                if _cmp.due(_cur, session.token_threshold) and (
                        _compact_cap <= 0 or _compact_n < _compact_cap):
                    _tried = _cur
                    _compact_n += 1
                    # compact 读的是 session.messages_json:先把当前 msgs(含本轮 user/
                    # pending/已完成工具轮)同步过去,否则会拿旧历史压缩并丢掉当前轮。
                    _persist()
                    _res = _cr.compact(session, auto=True)
                    _changed = _res[0] if isinstance(_res, (tuple, list)) else bool(_res)
                    if _changed:
                        msgs = messages_list(session.messages_json)
                        _n_user = len(msgs)
                        _persist()
        except Exception:
            pass
        # M4 每小轮边界注入"用户等待时的补充信息"(仅从第 2 个小轮起;首轮不注入)。
        # 多条**合并成一条** user,强前缀 PENDING_PREFIX;放在压缩之后(压缩会重写 msgs)。
        if poll_queue is not None and _r > 0:
            try:
                _raw_pend = list(poll_queue() or [])
            except Exception:
                _raw_pend = []
            _pend = []
            _pend_img_base = _turn_img_base
            for _x in _raw_pend:
                if isinstance(_x, dict):
                    _pt = str(_x.get("text") or "")
                    for _pw in (_x.get("warnings") or []):
                        _emit_dim("⚠ " + str(_pw))
                    _pimgs = _x.get("images") or []
                    if _pimgs and getattr(session, "vision_disabled", False):
                        for _pp in _pimgs:
                            _emit_dim("⚠ 当前模型不支持图片输入,已跳过: %s" % _pp)
                        for _i in range(1, len(_pimgs) + 1):
                            _pt = _pt.replace(
                                "【图%d】" % _i,
                                "【图%d：图片未发送（当前模型不支持图片输入）】" % (_pend_img_base + _i), 1)
                        _pt = (_pt + ("\n" if _pt else "") +
                               "(系统提示:当前模型不支持图片输入,已跳过 %d 张图片)" % len(_pimgs))
                    elif _pimgs:
                        _pt, _pok, _psh, _pwarns = _attach_user_images(
                            _pt, _pimgs, start_index=_pend_img_base)
                        for _pw in _pwarns:
                            _emit_dim("⚠ " + str(_pw))
                    if _pimgs:
                        _pend_img_base += len(_pimgs)
                    _pt = _renumber_pending_files(_pt)
                    if str(_pt).strip():
                        _pend.append(_pt)
                else:
                    _sx = str(_x).strip()
                    if _sx:
                        _pend.append(_renumber_pending_files(_sx))
            _turn_img_base = _pend_img_base
            if _pend:
                msgs.append({"role": "user", "content": PENDING_PREFIX + "\n" + "\n".join(_pend)})
                _persist()
                try:
                    from wchat_py.render import dim_after as _diminj
                    sys.stdout.write(" " + _diminj(" ", "（已把你等待时补充的信息并入本轮一起发给模型）") + "\n")
                    sys.stdout.flush()
                except Exception:
                    pass
        _persist()
        try:
            text, tcs, err = call_llm(msgs)
        except Aborted as _ab:
            # 保留语义:**不删** msgs[_n_user:]。这里已有的都是**完整配对**的工具轮
            # (assistant(tool_calls) 后紧跟对应数量的 tool 结果),删掉等于下一句重发时
            # 再跑一遍工具、再付一次全量输入。中止那一次 call_llm 尚未往 msgs 追加任何东西,
            # 所以此刻 msgs 本身就停在"上一个完整状态",合法。
            # 已流出但未落库的半截正文,作为一条**无 tool_calls** 的 assistant 消息保留,
            # 让模型能接着补;而半截/未执行的 tool_calls **绝不落地**——孤儿 tool_calls
            # 会让下一轮请求被网关 400。
            _partial = getattr(_ab, "text", "") or ""
            if _partial.strip():
                msgs.append({"role": "assistant", "content": _partial})
            _persist()
            try:
                _ab.kept_msgs = len(msgs) - _n_user
            except Exception:
                pass
            raise
        except Exception as _le:
            # 非预期异常(通信/实现 bug)也要保留当前 user/已完成工具轮,不能丢整轮。
            _err = "API 请求失败(内部异常: %s): %s" % (type(_le).__name__, _le)
            try:
                sys.stderr.write(_err + "\n")
                sys.stderr.flush()
            except Exception:
                pass
            _persist()
            try:
                refresh_usage(session)
            except Exception:
                pass
            return _err
        if err:
            # 端点拒绝图片(模型不具备视觉能力):记住并丢掉活图,重试一次不带图的请求;
            # 否则用户每贴一次图都会稳定 400,且历史里一直带着 image_url 永不恢复。
            try:
                from wchat_py import img as _img, imgstate as _ist
                if (not getattr(session, "vision_disabled", False)
                        and _ist.live_stats()[0] > 0 and _img.reject_wording(err)):
                    session.vision_disabled = True
                    _n_drop = len(_ist.live_items())
                    for _fp, _st in list(_ist.live_items()):
                        _ist.drop_ref(_st.get("ref"), "vision-unsupported")
                    _emit_dim("⚠ 当前模型不支持图片输入,已移除 %d 张图片并自动重试不带图的请求" % _n_drop)
                    _persist()
                    continue
            except Exception:
                pass
            # 请求失败自愈(对齐 master retry_after_compact):判定是上下文越界就
            # 压缩后重发一次。没有它,越界 = 直接失败,用户手动重发又付一次全量输入。
            try:
                from wchat_py import cli as _cli
                _persist()           # compact 必须看到当前 user/pending/tool 轮
                if _cli._retry_after_compact(session, msgs, err):
                    msgs = messages_list(session.messages_json)
                    _n_user = len(msgs)
                    _persist()
                    continue
            except Exception:
                pass
            _persist()
            try:
                refresh_usage(session)
            except Exception:
                pass
            return err
        if tcs:
            # 畸形 tool_call 统一处理:缺 id 合成稳定 id;空 name 写成占位名,
            # 执行侧不调工具但补配对的 error tool 结果(保证 assistant/tool 始终成对)。
            try:
                _lu
            except NameError:
                from wchat_py import looputil as _lu
            msgs.append({"role": "assistant", "content": text or None,
                         "tool_calls": _lu.wire_tool_calls(tcs)})
            _persist()
            _cancelled_mid = False
            for i, tc in enumerate(tcs):
                try:
                    session.tool_round = int(session.tool_round or 0) + 1
                except (TypeError, ValueError):
                    session.tool_round = 1
                _nm_raw = tc.get("name") or ""
                _cid = str(tc.get("id") or "").strip() or ("call_%d" % i)
                _is_cancel = False
                try:
                    from wchat_py import cancel as _cancel_mod
                    _is_cancel = bool(_cancel_mod.cancelled())
                except Exception:
                    _is_cancel = False
                if _is_cancel:
                    _cancelled_mid = True
                    out = ("错误:用户已中断本轮,本次工具调用未执行。"
                           "已保留当前上下文;后续可直接补充或重试。")
                elif not _nm_raw.strip():
                    out = ("错误:这条工具调用缺少工具名(name=%r, id=%r),无法执行。"
                           "请重新发起这次调用并带上完整的工具名与 id。"
                           % (_nm_raw, _cid))
                else:
                    try:
                        out = run_tool(_nm_raw.strip(), tc.get("arguments") or "{}")
                    except Exception as _te:
                        out = ("错误:工具 %s 执行内部异常(%s): %s。"
                               "本次异常已作为工具结果回传;请根据错误调整或换方案。"
                               % (_nm_raw.strip(), type(_te).__name__, _te))
                msgs.append({"role": "tool", "content": _lu.tool_result_content(out),
                             "tool_call_id": _cid})
                _persist()
            if not _cancelled_mid:
                try:
                    from wchat_py import cancel as _cancel_mod
                    _cancelled_mid = bool(_cancel_mod.cancelled())
                except Exception:
                    pass
            if _cancelled_mid:
                _ab = Aborted()
                try:
                    _ab.kept_msgs = len(msgs) - _n_user
                except Exception:
                    pass
                _persist()
                raise _ab
            continue
        hit_limit = False
        msgs.append({"role": "assistant", "content": text or ""})
        _persist()
        break
    if hit_limit:
        from wchat_py.render import dim_after as _dim2
        print(" " + _dim2(" ", "⏱ 已达工具轮次上限 %d(MAX_TOOL_ROUNDS),本轮结束;可再发\"继续\"接着跑"
                          % max_rounds))
    _persist()
    try:
        refresh_usage(session)
    except Exception:
        pass
    return text


def seed_system(s, base="You are a helpful assistant.", extra="", append_mcp=True):
    """用 system 消息初始化会话(新会话/刷新注入时用)。extra 可为技能清单文本。

    `append_mcp=False` 用于"base 已经是完整 system"(如 `cli._system_prompt_text()`,
    它自己就带了 MCP 段):否则 MCP 清单会被追加两遍,而且两份内容不一致。
    """
    text = base + (("\n\n" + extra) if extra else "")
    _mcp = os.environ.get("MCP_MANIFEST", "") if append_mcp else ""
    if _mcp:
        text += "\n\n" + _mcp
    s.messages_json = json.dumps([{"role": "system", "content": text}], ensure_ascii=False)
    s.msg_count = 1
    return text


def enter_auto(s, tier):
    """进入 auto 档（纯状态部分）：校验档位→置 auto_mode→清会话计数。回滚点/名单/刹车后续接。"""
    if tier not in s.auto_tiers:
        return None
    s.auto_mode = tier
    s.auto_approvals = 0
    s.deny_streak = 0
    s.ro_count = len(s.allow_ro)
    s.rw_count = len(s.allow_rw)
    return tier


def record_allow(s):
    s.auto_approvals += 1
    s.deny_streak = 0
    return s.auto_approvals


def record_deny(s):
    """连续拒绝 +1；达到阈值返回 True(刹车)。任一放行清零由 record_allow 负责。"""
    s.deny_streak += 1
    return s.deny_streak >= s.deny_streak_max


def make_checkpoint(s, work_root=None):
    """回滚点：work_root 是 git 仓库则记 HEAD 短哈希到 auto_ck_note；否则清空。"""
    import subprocess
    wr = work_root or os.environ.get("WORK_ROOT") or os.getcwd()
    try:
        out = subprocess.run(["git", "-C", wr, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            s.auto_ck_note = "git@" + out.stdout.strip()
            return s.auto_ck_note
    except Exception:
        pass
    s.auto_ck_note = ""
    return ""


def refresh_usage(s):
    """把"最近一次真实请求"的用量从 env 回填到活会话对象,并重算活图数。

    为什么需要:usage 由 `cli._call_llm` 写进 env(`WCHAT_LAST_*`),但 **TUI 路径没有 on_final /
    `_sync_runtime`** 把它同步回 `Session`;而 `/u`(usage_lines)读的是 Session 字段 —— 不刷新就
    永远显示"本次会话还没有拿到带 usage 的请求"、图片计费恒 0。活图数同理:img_ref_count 历史上
    从未被任何地方计算过(只从 env 读、没人写),所以恒 0。

    只在 `WCHAT_LAST_USAGE_SEEN == "1"`(本次请求确实带回了 usage)时才覆盖 token,避免把上一次
    的残留值或字节粗算当成真值。活图数 = 上下文 messages 里仍存在的 [[IMGREF:...]] 引用(去重)。
    """
    def _i(k):
        try:
            return int(os.environ.get(k) or 0)
        except (TypeError, ValueError):
            return 0
    if os.environ.get("WCHAT_LAST_USAGE_SEEN") == "1":
        s.last_prompt_tokens = _i("WCHAT_LAST_PROMPT_TOKENS")
        s.last_cached_tokens = _i("WCHAT_LAST_CACHED_TOKENS")
        s.last_image_tokens = _i("WCHAT_LAST_IMAGE_TOKENS")
    try:
        from wchat_py import imgstate as _ist
        s.img_ref_count = _ist.live_image_part_count(messages_list(s.messages_json))
    except Exception:
        pass
    return s


def usage_lines(s):
    from wchat_py import render as _render
    est = len((s.messages_json or "").encode("utf-8")) * 2 // 5
    cur = s.last_prompt_tokens if s.last_prompt_tokens > 0 else est
    pct = ("%d%%" % (cur * 100 // s.token_threshold)) if s.token_threshold > 0 else "?"
    if s.last_prompt_tokens > 0:
        _ctx = "%d tokens / 压缩点 %d（已用 %s）" % (cur, s.token_threshold, pct)
    else:
        _ctx = ("约 %d tokens（字节粗算，下次请求后刷新）/ 压缩点 %d（已用 %s）"
                % (cur, s.token_threshold, pct))
    rows = [
        ("消息条数", "%d 条" % s.msg_count),
        ("上下文", _ctx),
    ]
    if s.ctx_window > 0:
        wpct = "%d%%" % (cur * 100 // s.ctx_window)
        rows.append(("窗口", "%d tokens（已用 %s） · 越界基准 %d"
                           % (s.ctx_window, wpct, s.ctx_overflow_gate)))
    if s.last_prompt_tokens > 0:
        rows.append(("上次请求", "缓存 %d/%d tokens · 图片计费 %d tokens"
                              % (s.last_cached_tokens, s.last_prompt_tokens,
                                 s.last_image_tokens)))
    else:
        rows.append(("上次请求", "尚无 usage · 图片计费 %d tokens" % s.last_image_tokens))
    rows.append(("活图", "%d 张在上下文" % s.img_ref_count))
    rows.append(("图片观测", "合法改写 %d · 意外改写 %d · 约 %d tokens"
                          % (s.img_prune_events, s.img_obs_unexpected, s.img_obs_tokens)))
    rows.append(("自标定", "%d 条样本（model=%s · AUTOCAL=%d）"
                        % (s.calib_count, s.model if s.model else "?", s.autocal)))
    out = _render.info_panel("上下文与用量", rows).rstrip("\n").split("\n")
    try:
        from wchat_py import skill as _sk
        _rep = _sk.injection_report()
        _meta = _sk.read_stats_meta()
        if _rep.get("installed_total", _rep["total"]) > 0:
            _sc = _rep.get("installed_scopes") or _rep.get("scopes") or {}
            _inst = _rep.get("installed_total", _rep["total"])
            _srows = [
                ("技能", "装了 %d 个（项目 %d / 全局 %d） · 清单 %d/%d tokens"
                        % (_inst, _sc.get("project", 0), _sc.get("global", 0),
                           _rep["used"], _rep["budget"])),
            ]
            _gcnt, _pcnt = _sk.read_counts_scoped()
            _names = sorted(set(_gcnt) | set(_pcnt))
            _read_desc = ("（%s）" % ", ".join(_names[:6])) if _names else ""
            _srows.append(("本机读过", "%d 个%s · 全局 %d / 本项目 %d"
                                  % (len(_names), _read_desc,
                                     sum(_gcnt.values()), sum(_pcnt.values()))))
            if not _meta["trusted"]:
                _since = _meta.get("since") or 0
                _srows.append(("注意", "使用统计自 %s 起才有记录，历史使用无法回溯（暂按最近修改排序）"
                                       % (time.strftime("%Y-%m-%d", time.localtime(_since))
                                          if _since > 0 else "本次启动")))
            if _rep["degraded"]:
                _srows.append(("降级", "仅名字：%s" % ", ".join(_rep["degraded"])))
            if _rep["dropped"]:
                _srows.append(("省略", ", ".join(_rep["dropped"])))
            if _rep.get("limit_omitted"):
                _srows.append(("未列入", "超过 SKILL_MAX_INJECT=%d：%s"
                                       % (_rep.get("max_inject", 0),
                                          ", ".join(_rep["limit_omitted"]))))
            out += _render.info_panel("技能", _srows).rstrip("\n").split("\n")
    except Exception:
        pass
    return out
