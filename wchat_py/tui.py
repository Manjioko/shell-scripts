#!/usr/bin/env python3
"""Textual 全屏交互前端(交互唯一入口;缺 textual 无法交互)。

基于 Textual 构建,从根本上消除旧内联输入框的 resize/切 tab 残影与流箱漂移。

M0:外壳 + 输出路由 + 输入→一轮。
M1:流式 —— 模型增量逐字进入**内容框内**的 live 区(#live 嵌在带边框的 #contentbox 里,
    看起来就在内容区内),完结后整段落进富文本日志(#content RichLog,markdown 渲染)。
M2:① 确认/审批走 MapConfirmModal(stdin 归事件循环,不能 readline);② 输入改用多行
    TextArea:回车发送、行尾 `\\` 续行、Ctrl+F 选文件;③ `-q` 等元命令经 classify+on_meta
    分发;④ 思考文本 dim 显示。

单线程安全事件队列:stream(增量,区分正文/思考)/log(横幅/工具/错误)按**发出顺序**入队,
主线程定时 drain 入 widget;遇 log 先把 live 定稿再写日志(流式正文在工具横幅之前)。

懒加载 textual:没装则 available()=False,由 cli.main 回退旧交互。

公开接口:
    available() -> bool
    make_app(handle_line, *, banner="", on_meta=None) -> App
    run_tui(handle_line, *, banner="", on_meta=None) -> int
    TuiStdout(app, style=None)
"""
import os
import queue
import re
import sys


def available():
    try:
        import textual  # noqa: F401
        return True
    except Exception:
        return False


def _terminal_likely_supports_tgp():
    """是否已知支持 Kitty Terminal Graphics Protocol(TGP)。

    不能对所有终端都发 TGP 能力查询:Apple Terminal 等不支持 APC(ESC _ ... ST)
    的终端会把查询原文打印出来,表现为退出后命令行残留
    `Gi=1339225938,s=1,v=1,a=q,t=d,f=24;AAAA%`。只有已知 TGP 终端才保留查询;
    其它终端仍保留 DA/Sixel/单元格尺寸探测。"""
    try:
        tp = (os.environ.get("TERM_PROGRAM") or "").strip().lower()
        term = (os.environ.get("TERM") or "").strip().lower()
        if os.environ.get("KITTY_WINDOW_ID") or os.environ.get("WEZTERM_EXECUTABLE"):
            return True
        if tp in ("wezterm", "ghostty", "kitty", "rio"):
            return True
        if any(x in term for x in ("kitty", "wezterm", "ghostty", "rio")):
            return True
    except Exception:
        pass
    return False


def _configure_textual_image_probe():
    """在 import textual_image.widget 前屏蔽非 TGP 终端的 Kitty 图形查询。

    textual_image import 时会自动 probe 终端;probe 的批量查询里含一条
    `ESC_Gi=...,a=q,t=d,f=24;AAAA ESC\\`。不支持 APC 的终端会把它当普通文本
    显示在屏幕/退出后的 shell 里。把 `_tgp_support_query` 换成返回空串即可:
    DA/Sixel/尺寸查询继续工作,只是不向不支持 TGP 的终端发送那条 APC。"""
    try:
        from textual_image import _terminal as _ti_term
        if not _terminal_likely_supports_tgp():
            _ti_term._tgp_support_query = lambda: ""
        return True
    except Exception:
        return False


def _preheat_textual_image():
    """在 Textual 接管 stdin 前预热 textual_image(避免首次图片预览阻塞)。

    必须先屏蔽非 TGP 终端的 Kitty 图形查询,否则 Apple Terminal 会把查询打印成
    `Gi=...,s=1,v=1,a=q,...` 残留在退出后的终端里。"""
    try:
        if sys.__stdout__ is None or not sys.__stdout__.isatty():
            return False
        _configure_textual_image_probe()
        import textual_image.widget  # noqa: F401
        return True
    except Exception:
        return False


def _is_wsl_platform():
    """是否运行在 WSL(Windows Subsystem for Linux)里。"""
    try:
        if os.environ.get("WSL_DISTRO_NAME"):
            return True
    except Exception:
        pass
    try:
        with open("/proc/version", "r", encoding="utf-8", errors="replace") as f:
            return "microsoft" in f.read().lower()
    except Exception:
        return False


def _make_textual_image(image, **kwargs):
    """创建 Textual 图片控件:普通终端用 AutoImage(TGP/Sixel/halfcell 自动选),
    WSL2 下强制 HalfcellImage —— WSL/ConPTY 里 textual_image 可能经 DA1 探到 Sixel
    并被选成 SixelImage,但 Windows Terminal/WSL 链路上 Sixel 常渲染为空白(缩略图/回显
    都看不见);HalfcellImage 是纯 ▀ 块字符+24-bit 颜色,任何终端都稳定可见。
    也可用 WCHAT_IMAGE_PROTOCOL=halfcell 手动强制。"""
    from textual_image import widget as _tiw
    try:
        _force = str(os.environ.get("WCHAT_IMAGE_PROTOCOL") or "").strip().lower()
    except Exception:
        _force = ""
    if _is_wsl_platform() or _force in ("halfcell", "half", "block", "blocks"):
        return _tiw.HalfcellImage(image, **kwargs)
    return _tiw.AutoImage(image, **kwargs)


# ---------- 终端应答过滤(TUI 输入侧) ----------
# 现象:TUI 输入框(TextArea)里冒出 `^]11;rgb:0000/0000/0000`,回车后还会当正文发给模型。
# 成因:子进程(gh / vim / mdcat / codex / opencode / tmux —— 本机 PATH 上多个可执行文件
#   内嵌 `\x1b]11;?` 这条查询)问终端"背景色是什么",终端**必定**回一段 OSC 应答;子进程早已退出,
#   应答留在 pty 输入队列等**下一个读者**。TUI 下 stdin 归 Textual 的 `XTermParser`:它对
#   OSC(`ESC ]…`)/DCS(`ESC P…`)序列**完全没有分支** —— 既不匹配光标报告/鼠标/模式报告,也不在
#   按键表里,于是走 `reissue_sequence_as_keys` 被**逐字符当按键重放**,ESC→`^`、其余→字面字符,
#   正好拼成用户看到的 `^]11;rgb:…`。实测(Textual 8.2.8):
#     list(XTermParser().feed(b"\x1b]11;rgb:0000/0000/0000\x1b\\"))  → 23 个 Key,
#   拼起来 == '^]11;rgb:0000/0000/0000'。
# 判据**刻意只丢 OSC/DCS**:DA1/DA2、kitty 键盘标志、DECRPM 模式报告、DSR 光标报告这几类
#   Textual 会**正常消费**(实测:0 事件,或正确的 CursorPosition / TerminalSupportsSynchronizedOutput),
#   而且它靠这些做终端能力与光标探测;照搬非 TUI 输入框那套"四类全丢"会破坏键盘协议/同步输出/
#   光标定位。wchat 自身从不发这类查询(测试 T17 有静态守卫),应答只可能来自子进程残留,剥离安全。
# **在读者侧堵**,不追谁查询;只丢整段可识别应答,判不动的一律放行(误吞一个按键比漏一条应答严重得多)。
_OSC_DCS_RESP_RE = re.compile(r"\x1b[\]PX^_][^\x1b\x07]*(?:\x1b\\|\x07)")

# Kitty 键盘协议的「带关联文本」变体:`ESC [ 键 ; 修饰 ; 文本码点:… u`(三字段)。
# 现象:中文输入法把「文件选择器」按空格上屏时,终端发出
#   `ESC[32;;25991:20214:36873:25321:22120u`(键=空格32,空修饰,文本=五个字的码点)。
# 成因:Textual 8.2.8 的扩展键解析(_parse_extended_key 的 _re_extended_key)只认两字段,
#   三字段(带 text)整条认不出 → 走 reissue_sequence_as_keys 逐字符重放 → 输入框里拼成
#   字面 `^[32;;25991:…u`(实测 36 个 Key)。"文件选择器" = chr(25991)…chr(22120)。
# 修法:**解码出 text 字段的真实文本**替换整条序列(不是丢 —— 丢了就丢字;空格是上屏键,不该留)。
# 只在 text 全部可打印时替换,拿不准的(含控制字符等)一律原样放行,误吞比漏一条更糟。
_CSI_U_TEXT_RE = re.compile(
    r"\x1b\[[0-9]+(?::[0-9]+)*;[0-9]*(?::[0-9]+)*;([0-9]+(?::[0-9]+)*)u")


def _fix_csi_u_text(s):
    """把「带关联文本的 CSI-u」序列解码成它携带的文本,其余原样返回。"""
    if not s or isinstance(s, (bytes, bytearray)) or "\x1b" not in s:
        return s

    def _rep(m):
        try:
            cps = [int(x) for x in m.group(1).split(":") if x]
            text = "".join(chr(cp) for cp in cps)
        except Exception:
            return m.group(0)
        # 只拒**控制字符**(C0/C1):它们不该出现在一次文本上屏里,放行有风险。
        # 组合附加符(U+0300…)、零宽连接符(ZWJ U+200D)、私用区(PUA)、emoji、CJK 等
        # **一律放行** —— 用 str.isprintable() 当门槛会把这些统统判成"不可打印"而漏解,
        # 那正是"组合 emoji / 某些输入法私用区字符"仍会乱码的原因。
        if text and not any((ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f) for c in text):
            return text
        return m.group(0)          # 解不出/含控制字符:不认,原样放行(交给下游,行为不劣化)

    return _CSI_U_TEXT_RE.sub(_rep, s)

# 提示行(dim │ 前缀)剥离:提示行用 `\033[2m│\033[0m ` 加一根暗色竖线来模拟"次要/说明"样式
# (见 cli.inp_msg、render.BAR)。TUI 里不需要这根竖线 —— 统一改成"思考内容灰 + 斜体"
# (见 WchatApp._hint_text),既干净又和 placeholder/状态行同档。
# 只匹配行首这一种 hint 前缀;工具框线的 `   │ `(3 空格 + 裸竖线,无 ANSI)不受影响。
_HINT_BAR_RE = re.compile(r"^\x1b\[2m│\x1b\[0m ?")


def _strip_terminal_responses(s):
    """丢掉整段可识别的 OSC/DCS 终端应答(BEL 或 ST 终止),其余原样返回。"""
    if not s or "\x1b" not in s:
        return s
    return _OSC_DCS_RESP_RE.sub("", s)


def _install_response_filter():
    """把 Textual 的 `XTermParser.feed` 包一层:喂给解析器前先丢掉 OSC/DCS 终端应答。

    为什么包在 `feed` 上:各 driver(linux / linux_inline / web / win32)都
    `from textual._xterm_parser import XTermParser` 后 `parser.feed(...)`;改**类方法**一处即可
    覆盖全部 driver(它们在应用 mode 启动时才 `feed = parser.feed`,取到的是包好的方法)。

    **过滤后为空但原始非空**时直接返回空、绝不喂空串 —— Textual `Parser.feed("")` 是 **EOF 信号**
    (`self._eof=True` + throw ParseEOF),喂空会误关解析器。任何一步拿不到(版本漂移)都静默跳过、
    退回原行为,绝不因加固而崩。"""
    try:
        from textual._xterm_parser import XTermParser
    except Exception:
        return False
    orig = getattr(XTermParser, "feed", None)
    if orig is None:
        return False
    if getattr(orig, "_wchat_osc_filter", False):
        return True

    def feed(self, data):
        if data:
            filtered = _strip_terminal_responses(data)
            filtered = _fix_csi_u_text(filtered)       # 带文本的 kitty CSI-u → 真实文本
            if filtered != data and not filtered:
                return ()                       # 整块都是应答 → 不产出事件,也不触发 EOF
            data = filtered
        return orig(self, data)

    feed._wchat_osc_filter = True
    XTermParser.feed = feed
    return True


class TuiStdout:
    """sys.stdout/stderr 的 shim:写入投进 app 事件队列。status=True 走状态区(输入框上方),
    否则走内容区。这样 auto 横幅/usage 等"侧栏信息"不污染对话正文。"""

    def __init__(self, app, style=None, status=False):
        self._app = app
        self._style = style
        self._status = status

    def write(self, s):
        if s:
            self._app._q.put(("status" if self._status else "log", str(s), self._style))

    def flush(self):
        pass

    def isatty(self):
        return False


# 前台耗时 shell 的倒计时:跑超过这么多秒仍未结束,才把状态行换成"倒计时 x 秒"
# (快速命令不出现,避免"倒计时600闪一下")。
_CD_THRESHOLD = 3.0


class _SimplestStdout:
    """-simplest 回合内的 sys.stdout shim:工具横幅/结果/输出箱不直接上屏,但**收进活动块**。

    投 ("simplest_log", ...) 事件;`_drain` 收到后先过 `_simplest_segment_end()`(收尾当前
    正文段 + 在下方起新的等待状态行),再把文本收进当前 ActivityBlock 的隐藏明细——折叠态
    不可见,点击头行展开可看(思考全文 + 工具调用横幅/状态摘要)。
    stderr 仍走 TuiStdout(style='bold red') → 报错照常显示。
    另:前台 shell 的起止经 note_shell() 投 ("shell_countdown_start"/"end") 事件,驱动耗时倒计时。
    """

    def __init__(self, app):
        self._app = app

    def write(self, s):
        if s:
            s2 = str(s)
            # 打断提示单独走事件:不改写活动块头/不新建空等待块,由 _on_turn_done 统一切成「任务中断」
            if "⏹ 已中断" in s2 or "已中断。本轮已完成的部分已保留" in s2:
                self._app._q.put(("simplest_abort", s2, None))
            else:
                self._app._q.put(("simplest_log", s2, None))

    def note_shell(self, phase, total=None):
        """前台 shell 起(start,带限时秒数)/止(end):投事件给 _drain 驱动倒计时覆盖。"""
        try:
            if phase == "start":
                self._app._q.put(("shell_countdown_start", float(total or 0), None))
            else:
                self._app._q.put(("shell_countdown_end", None, None))
        except Exception:
            pass

    def flush(self):
        pass

    def isatty(self):
        return False


def _pretty_path(p):
    """把绝对路径里的家目录缩成 `~`,用于输入框上方的工作目录栏(短小好读)。
    只在**整段是家目录或其子路径**时替换,避免 `/Users/jwanxt` 被误缩成 `~xt`。"""
    try:
        home = os.path.realpath(os.path.expanduser("~"))
        p = os.path.realpath(p)
        if home and home != "/" and (p == home or p.startswith(home + os.sep)):
            return "~" + p[len(home):]
    except Exception:
        pass
    return p


_SYSTEM_DIRS = ("/usr", "/etc", "/var", "/bin", "/sbin", "/System", "/Library")


def _validate_workdir(path):
    """校验候选工作目录能否作为 WORK_ROOT。返回 (ok, realpath 或 拒绝原因)。

    为什么这些必须拒:WORK_ROOT 是硬墙(P1–P3)与 auto 的信任边界。把它设成 `/` 或 `~` 会让
    `pathutil.in_root_exempt` / `hardwall._creds_all_exempt` 的"工作根==HOME 或 / 则边界失效"
    特判生效 —— 整台机器都成"目录内",墙形同虚设;系统目录与他人家目录同理(会把一堆系统/凭据
    文件算进"根内"而被豁免)。所以这些一律拒,从源头堵死。"""
    try:
        p = os.path.realpath(os.path.expanduser(path))
    except Exception:
        return False, "路径无法解析"
    if not os.path.exists(p):
        return False, "目录不存在: %s" % p
    if not os.path.isdir(p):
        return False, "不是目录: %s" % p
    home = os.path.realpath(os.path.expanduser("~"))
    if p == "/":
        return False, "不能把工作目录设为根目录 /(会让安全边界失效)"
    if home and p == home:
        return False, "不能把工作目录设为家目录本身(会让安全边界失效)"
    for d in _SYSTEM_DIRS:
        rd = os.path.realpath(d)
        if p == rd or p.startswith(rd + os.sep):
            return False, "不能把工作目录设为系统目录 %s" % d
    for base in ("/Users", "/home"):
        rb = os.path.realpath(base)
        if p == rb:
            return False, "不能把工作目录设为用户家目录基 %s" % base
        if os.path.dirname(p) == rb and p != home:
            return False, "不能把工作目录设为他人的家目录 %s" % p
    return True, p


# ─────────────────────────── 深浅主题色板 ───────────────────────────
# 为什么需要两套:深色终端里浅灰=层次、浅紫=强调;白底上浅灰会消失、浅紫会发粉,
# 而原本压暗背景的 #303030 分隔线又变成刺眼黑线。因此按语义分别维护 dark/light 色板。
_TUI_PALETTES = {
    "dark": {
        "text_primary": "#f0f0f0", "text_value": "#b8b8b8",
        "accent": "#bd93f9", "accent_hover": "#d0b0ff", "accent_active": "#e6c8ff",
        "info": "#61afef", "green": "#98c379", "yellow": "#e5c07b",
        "red": "#e06c75", "cyan": "#56b6c2", "orange": "#d19a66",
        "comment": "#7a828e", "code_gutter": "#707070", "code_text": "#c0c0c0",
        "code_builtin": "#e5c07b", "code_number": "#d19a66",
        "code_operator": "#9a9a9a", "code_punct": "#8a8a8a",
        "code_strong": "#e0e0e0", "code_emph": "#b0b0b0",
        "diff_add_bg": "#10331a", "diff_del_bg": "#3a1414",
        "search_hit_bg": "#5a4a00",
        "preview_title": "#d0d0d0", "preview_title_active": "#f0f0f0",
        "preview_meta": "#a8a8a8", "muted": "#909090", "faint": "#7a7a7a",
        "dot_sep": "#707070", "welcome_title": "#e6e6e6",
        "welcome_body": "#a0a0a0", "welcome_key": "#c0c0c0",
        "dir_file": "#8a8a8a", "dir_folder": "#c0c0c0",
        "thumb_bg": "#2a2e35",
        "hist_num": "#8a8a8a", "hist_num_hover": "#b0b0b0",
        "hist_name": "#d0d0d0", "hist_del": "#707070",
        "pager": "#d0d0d0", "pager_disabled": "#6a6a6a",
        "pager_mid": "#b0b0b0", "pager_hint": "#7a7a7a",
    },
    "light": {
        "text_primary": "#111827", "text_value": "#374151",
        "accent": "#6d28d9", "accent_hover": "#7c3aed", "accent_active": "#8b5cf6",
        "info": "#1d4ed8", "green": "#15803d", "yellow": "#b45309",
        "red": "#dc2626", "cyan": "#0e7490", "orange": "#c2410c",
        "comment": "#57606f", "code_gutter": "#7a8494", "code_text": "#374151",
        "code_builtin": "#b45309", "code_number": "#c2410c",
        "code_operator": "#4b5563", "code_punct": "#4b5563",
        "code_strong": "#111827", "code_emph": "#4b5563",
        "diff_add_bg": "#dcfce7", "diff_del_bg": "#fee2e2",
        "search_hit_bg": "#fde68a",
        "preview_title": "#1f2937", "preview_title_active": "#111827",
        "preview_meta": "#4b5563", "muted": "#4b5563", "faint": "#57606f",
        "dot_sep": "#9ca3af", "welcome_title": "#111827",
        "welcome_body": "#374151", "welcome_key": "#1f2937",
        "dir_file": "#6b7280", "dir_folder": "#374151",
        "thumb_bg": "#e5e7eb",
        "hist_num": "#4b5563", "hist_num_hover": "#1f2937",
        "hist_name": "#1f2937", "hist_del": "#57606f",
        "pager": "#374151", "pager_disabled": "#8a94a6",
        "pager_mid": "#4b5563", "pager_hint": "#57606f",
    },
}

# CSS 固定色 → 浅色主题映射(按角色尽量对应;少数边框/按钮冲突由 _LIGHT_CSS_EXTRA 修正)
_LIGHT_CSS_MAP = {
    "#bd93f9": "#6d28d9", "#d0b0ff": "#7c3aed", "#e6c8ff": "#8b5cf6",
    "#61afef": "#1d4ed8", "#98c379": "#15803d", "#e5c07b": "#b45309",
    "#e06c75": "#dc2626", "#56b6c2": "#0e7490", "#d19a66": "#c2410c",
    "#3a6df0": "#2563eb",
    "#e6e6e6": "#111827", "#d0d0d0": "#1f2937", "#c8c8c8": "#374151",
    "#c0c0c0": "#1f2937", "#b8b8b8": "#4b5563", "#b0b0b0": "#374151",
    "#a8a8a8": "#374151", "#9a9a9a": "#4b5563", "#8a8a8a": "#4b5563",
    "#808080": "#4b5563", "#777777": "#4b5563", "#707070": "#4b5563",
    "#6a6a6a": "#57606f", "#5c6370": "#57606f",
    "#5a5a5a": "#57606f", "#555555": "#57606f",
    "#4a4a4a": "#9ca3af", "#444444": "#9ca3af",
    "#3a3a3a": "#cbd5e1", "#383838": "#cbd5e1", "#303030": "#d1d5db",
    "#666666": "#57606f",
    "#7c5fbf": "#8b5cf6", "#9273d6": "#7c3aed", "#a78bfa": "#6d28d9",
}

# 深色主题 CSS 提亮映射:与浅色主题一样做一轮可读性/层次升级(暗底上原来偏暗的辅助灰
# 提高到更有层次的冷灰;强调紫/蓝/绿保持原色相,只提亮度)。
_DARK_CSS_MAP = {
    "#6a6a6a": "#7a7a7a",
    "#808080": "#909090",
    "#8a8a8a": "#9a9a9a",
    "#9a9a9a": "#a8a8a8",
    "#a8a8a8": "#b8b8b8",
    "#b8b8b8": "#c8c8c8",
    "#c0c0c0": "#d0d0d0",
    "#c8c8c8": "#d0d0d0",
    "#d0d0d0": "#e0e0e0",
    "#e6e6e6": "#f0f0f0",
    "#707070": "#8a8a8a",
    "#666666": "#7a7a7a",
    "#555555": "#707070",
    "#5a5a5a": "#707070",
    "#5c6370": "#7a828e",
    "#777777": "#8a8a8a",
}

_LIGHT_CSS_EXTRA = """
        /* 浅色主题修正:边框与按钮状态需要独立亮度,不能直接跟随灰阶映射 */
        WorkdirMenuModal .dialog, PickModal .dialog, ConfirmModal .dialog,
        InputModal .dialog, HistoryPickModal .dialog, ImageModal .dialog { border: round #8a94a6;
            background: #f8fafc; }
        #slashpanel, #content .activity > .activity-detail, #bgbar > #bgbody {
            border: round #b8c0cc; }
        InputModal #imput { border: round #b8c0cc; }
        InputModal #imput:focus { border: round #7c5cc4; }
        #inputrow { border: round #b8c0cc; border-title-color: #374151;
                    background: #fcfcfd; }
        #inputrow:focus-within { border: round #6d28d9; }
        #foot_model { color: #1f2937; }
        #dirtree, #fpbody, #content { scrollbar-color: #8a94a6;
            scrollbar-color-hover: #57606f; scrollbar-color-active: #4b5563; }
        ConfirmModal .btns Button,
        ConfirmModal .btns Button.-style-default,
        ConfirmModal .btns Button.-style-primary,
        ConfirmModal .btns Button.-style-warning,
        ConfirmModal .btns Button.-style-success,
        ConfirmModal .btns Button.-style-error { border: round #b8c0cc; color: #374151; }
        ConfirmModal .btns Button .button--label { color: #374151; }
        ConfirmModal .btns Button:hover { color: #111827; border: round #6b7280; }
        ConfirmModal .btns Button:hover .button--label { color: #111827; }
        ConfirmModal .btns Button:focus { color: #111827; border: round #6d28d9; }
        ConfirmModal .btns Button:focus .button--label { color: #111827; }
        #plusbtn { color: #374151; }
        .split { color: #8a94a6; }
        .dlgdivider { color: #d1d5db; }
        #input .text-area--selection, Screen > .screen--selection {
            background: #2563eb; color: #ffffff; }
"""


def _query_terminal_bg_luminance(timeout=0.12):
    """向终端发 OSC 11 查询背景色,返回亮度 0~1;非交互/无应答返回 None。

    只在 Textual 接管 stdin 前调用(普通终端原始模式),查询完立即恢复 termios。
    """
    try:
        import termios, tty, select, time
        sin, sout = sys.__stdin__, sys.__stdout__
        if sin is None or sout is None or not (sin.isatty() and sout.isatty()):
            return None
        infd, outfd = sin.fileno(), sout.fileno()
        old = termios.tcgetattr(infd)
        buf = b""
        try:
            tty.setraw(infd)
            os.write(outfd, b"\x1b]11;?\x07")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                r, _, _ = select.select([infd], [], [], max(0.0, deadline - time.monotonic()))
                if not r:
                    break
                chunk = os.read(infd, 1024)
                if not chunk:
                    break
                buf += chunk
                if b"\x07" in buf or b"\x1b\\" in buf:
                    break
        finally:
            try:
                termios.tcsetattr(infd, termios.TCSADRAIN, old)
            except Exception:
                pass
        m = re.search(rb"\x1b\]11;rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", buf)
        if not m:
            return None
        vals = []
        for hx in m.groups():
            h = hx.decode("ascii")
            vals.append(int(h, 16) / float((16 ** len(h)) - 1))
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]
    except Exception:
        return None


def _resolve_theme_mode():
    """决定用 dark 还是 light 主题:
    1) 环境变量 WCHAT_THEME=dark|light 强制覆盖(推荐/最可靠);
    2) auto(默认):先看 COLORFGBG,再向终端 OSC 11 查询背景色,失败回退 dark。"""
    raw = (os.environ.get("WCHAT_THEME") or "auto").strip().lower()
    if raw in ("light", "dark"):
        return raw
    try:
        cf = (os.environ.get("COLORFGBG") or "").strip()
        if cf:
            parts = [x for x in re.split(r"[;:]", cf) if x.strip().isdigit()]
            if parts:
                bg = int(parts[-1])
                if bg in (7, 15):
                    return "light"
                if 0 <= bg <= 15:
                    return "dark"
    except Exception:
        pass
    lum = _query_terminal_bg_luminance()
    if lum is not None:
        return "light" if lum >= 0.55 else "dark"
    return "dark"


def _css_for_theme(css, mode):
    table = _LIGHT_CSS_MAP if mode == "light" else _DARK_CSS_MAP
    def _rep(m):
        return table.get(m.group(0).lower(), m.group(0))
    out = re.sub(r"#[0-9a-fA-F]{6}", _rep, css)
    if mode == "light":
        return out + _LIGHT_CSS_EXTRA
    return out


def _tui_cache_root():
    ct = os.environ.get("CT_HOME") or os.path.join(
        os.environ.get("HOME", "") or os.path.expanduser("~"), ".ct")
    return os.path.join(ct, "cache")


def _video_frame_dir():
    """当前进程私有的视频首帧缓存目录(按 pid 隔离,退出清理)。"""
    return os.path.join(_tui_cache_root(), "video_frame", str(os.getpid()))


def _prune_video_frames(max_age=7 * 86400):
    """启动时清理陈旧视频首帧目录/文件(只删超过 max_age 且非本进程的)。"""
    import shutil
    import time
    root = os.path.join(_tui_cache_root(), "video_frame")
    try:
        if not os.path.isdir(root):
            return 0
        now = time.time()
        mypid = str(os.getpid())
        n = 0
        for name in os.listdir(root):
            p = os.path.join(root, name)
            try:
                age = now - os.path.getmtime(p)
            except OSError:
                continue
            if name == mypid or age < max_age:
                continue
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.unlink(p)
                n += 1
            except OSError:
                pass
        return n
    except Exception:
        return 0


def _cleanup_video_frames():
    import shutil
    try:
        shutil.rmtree(_video_frame_dir(), ignore_errors=True)
    except Exception:
        pass


def _open_path_in_file_manager(path):
    """用系统文件管理器打开目录(用户点击工作目录栏「在文件管理器打开」时调用)。
    这是**用户主动的 GUI 动作**,不经过模型工具链,与硬墙无关。返回 (ok, msg)。

    平台分派与 WSL2 的 `explorer.exe` 处理都在 `repl.open_in_file_manager`
    (与文件选择器放在一处,不必装 textual 也能单测);这里只做入口转发。"""
    try:
        from wchat_py.repl import open_in_file_manager
        return open_in_file_manager(path)
    except Exception as e:
        return False, "打不开文件管理器(%s)" % e


def make_app(handle_line, *, banner="", on_meta=None, first_turn="", on_workdir_change=None,
             token_info=None):
    """构造(不 run)WchatApp。handle_line(text, emit, stream, reason[, poll_pending]):
       emit(s)   -> log 通道(横幅/工具/错误)
       stream(s) -> live 区正文(普通亮度)
       reason(s) -> live 区思考(暗色 dim)
    第 5 个可选参数 poll_pending():返回运行期补充消息列表(M4 边输出边输入)。只有
    handle_line 接受 5 参时才传,否则按 4 参调用(向后兼容)。
    on_meta(action, arg) 处理元命令(-q 之外的 -u/-n/... );-q 由 app 直接退出。
    on_workdir_change(new_root) 在工作目录切换成功后调用(供 cli 侧按新根重建会话 system 提示;
    可选,缺省 None 则只改 cwd/env,不碰会话)。
    first_turn:非空时,进入后自动把这句话作为**第一轮**发出去(对应 `wchat "内容"`)。
    token_info() -> (used, limit):底栏 token 的数字来源。**必须给**,否则底栏只读
    `WCHAT_LAST_PROMPT_TOKENS` —— 那个变量被 `_call_llm` 在每轮开头清空(为记账准确),
    于是运行中会闪 0;且 `/l` 载入历史后根本没发过请求,它会一直是 0(用户实报两例)。
    由 cli 侧传入一个"真实 usage → 上次真值 → 字节粗算"的降级链(与 `/u` 同一套口径)。
    textual 缺失抛 RuntimeError。"""
    if not available():
        raise RuntimeError("textual 未安装")
    # 终端应答过滤(见 _install_response_filter):在 driver 输入线程起来前装好。
    # 幂等、失败静默退回原行为,不影响 TUI 启动。
    _install_response_filter()
    # 预热 textual_image(在 Textual 接管 stdin 前):失败静默(缺失/非 tty 时图片预览降级)。
    # 注意:内部会先屏蔽非 TGP 终端的 Kitty 图形查询,避免 Apple Terminal 残留 `Gi=...` 垃圾。
    _preheat_textual_image()
    from textual.app import App, ComposeResult
    from textual.widgets import Static, Button, Label, TextArea, Input, OptionList, DirectoryTree as FilteredDirectoryTree
    from textual.widgets.option_list import Option
    from textual.containers import Vertical, Horizontal, Container, VerticalScroll, HorizontalScroll
    from textual.screen import ModalScreen
    from textual.binding import Binding
    from textual.message import Message
    from rich.text import Text
    from wchat_py.mdstyle import build_markdown, markdown_theme
    from textual import work
    import threading
    import inspect
    # 深/浅主题:按终端背景(或 WCHAT_THEME 显式覆盖)选语义色板
    _theme_mode = _resolve_theme_mode()
    _pal = _TUI_PALETTES[_theme_mode]

    # ---- 可选/可复制的 markdown 正文 ----
    # 为什么需要它:正文若用 rich.markdown.Markdown(一个 rich *renderable*)渲染,
    # `Static._render()` 得到的是 `RichVisual`。Textual 的拖拽选中靠屏幕坐标→文本偏移的
    # 映射,而这个映射来自渲染片段的 `style.meta["offset"]` 元数据 —— 只有 `Content`
    # (Text 渲染后的产物)才带它,RichVisual 不带。于是 `get_widget_and_offset_at()` 在正文上
    # 返回 `offset=None`,选中状态机根本建不出针对正文的 Selection → 正文永远选不中、复制不了
    # (而思考/工具是 Text→Content,带 offset,所以可选)。这是"正文不可选"的真因。
    # 修法:把 markdown **按控件当前宽度**预渲成 ANSI,再转成 rich `Text`(→ `Content`)显示。
    # 这样既有样式(颜色/框线都在 ANSI 里),又带 offset 元数据 → 可被原生选中/复制。
    # 宽度变化时(on_resize)按新宽度重渲,保证"显示折行"与"复制文本"始终一致。
    def _render_md_to_text(md_source, width):
        import io as _io
        from rich.console import Console as _Console
        from rich.text import Text as _RText
        buf = _io.StringIO()
        con = _Console(width=width, file=buf, force_terminal=True,
                       color_system="truecolor", highlight=False)
        try:
            con.push_theme(markdown_theme(light=(_theme_mode == "light")))
        except Exception:
            pass
        con.print(build_markdown(md_source, light=(_theme_mode == "light")), end="")
        return _RText.from_ansi(buf.getvalue())

    class _MarkdownStatic(Static):
        def __init__(self, md_source, *args, **kwargs):
            self._md_source = md_source          # 原始 markdown 源串(宽度变化时重渲用)
            super().__init__("", *args, **kwargs)
            # **先按兜底宽度渲一次**,保证 .content 立即可读 —— 否则从构造到 on_mount 的
            # 真正宽度确定之前,控件内容是空串,任何"按 .content 取正文"的调用(测试的
            # _content_text、剪贴/断言的采样)会偶发看不到刚挂上的答案(实测会让 M4 队列
            # 用例 ~1/3 概率红)。拿到真实宽度后 on_mount/on_resize 会重渲覆盖。
            self._rendered_w = -1
            try:
                self.update(_render_md_to_text(md_source, 100))
            except Exception:
                pass

        def _reflow(self):
            try:
                w = self.content_size.width or self.size.width or 0
                if w <= 0 or w == self._rendered_w:
                    return
                self._rendered_w = w
                self.update(_render_md_to_text(self._md_source, w))
            except Exception:
                pass

        def on_mount(self):
            self._reflow()
            # 首次挂载时宽度可能尚未确定(0)→ 布局完成后再补一次,避免正文空着。
            try:
                self.call_after_refresh(self._reflow)
            except Exception:
                pass

        def on_resize(self, event):
            self._reflow()

        def get_selection(self, selection):
            # offset 现在由 Content 原生提供,父类能正确抽取;这里只做一次"去行尾补白",
            # 让复制出来的正文干净(rich 渲成定宽会产生行尾空格)。
            res = super().get_selection(selection)
            if res is None:
                return None
            text, ending = res
            return "\n".join(ln.rstrip() for ln in text.split("\n")), ending

    # 预览语法高亮共用一套「低饱和」色板:与整体 UI 的紫/蓝/灰同源,不抢主内容正文。
    # 注意:这些是给 Rich Text 用的固定真彩色,不依赖终端 ansi 映射(黑白终端也稳)。
    _CODE_GUTTER_COLOR = _pal["code_gutter"]
    _CODE_TEXT_COLOR = _pal["code_text"]

    def _code_token_style(ttype):
        """pygments token → 克制的 rich 样式(颜色来自当前深浅主题色板)。"""
        try:
            from pygments.token import Token as _Tok
        except Exception:
            return ""
        if ttype in _Tok.Comment:
            return "italic " + _pal["comment"]
        if ttype in _Tok.Keyword:
            return _pal["accent"]
        if ttype in _Tok.Name.Function or ttype in _Tok.Name.Class \
                or ttype in _Tok.Name.Decorator:
            return _pal["info"]
        if ttype in _Tok.Name.Builtin:
            return _pal["code_builtin"]
        if ttype in _Tok.Literal.String.Backtick:
            return _pal["info"]
        if ttype in _Tok.Literal.String or ttype in _Tok.String:
            return _pal["green"]
        if ttype in _Tok.Literal.Number or ttype in _Tok.Number:
            return _pal["code_number"]
        if ttype in _Tok.Operator:
            return _pal["code_operator"]
        if ttype in _Tok.Punctuation:
            return _pal["code_punct"]
        if ttype in _Tok.Generic.Heading or ttype in _Tok.Generic.Subheading:
            return "bold " + _pal["accent"]
        if ttype in _Tok.Generic.Strong:
            return "bold " + _pal["code_strong"]
        if ttype in _Tok.Generic.Emph:
            return "italic " + _pal["code_emph"]
        if ttype in _Tok.Generic.Inserted:
            return _pal["green"]
        if ttype in _Tok.Generic.Deleted:
            return _pal["red"]
        if ttype in _Tok.Name.Tag:
            return _pal["info"]
        if ttype in _Tok.Name.Attribute:
            return _pal["info"]
        return ""

    def _syntax_to_text(code, lexer, width, wrap=False):
        """把代码按低饱和色板渲染成 rich Text(带行号槽,可选中/复制)。

        为什么不用 Static(Syntax):Syntax 渲出的是 RichVisual,不带 offset 元数据 → 选不中、
        复制不了。这里直接用 pygments 流式 token 逐行拼 Text(→Content),既保留多行字符串/
        注释状态,又能完全控制行号颜色、正文亮度与折行策略。
        wrap=True(用于 Markdown/txt 等说明文本):按显示宽度在渲染层折行,续行用 5 格
        空白行号槽对齐;wrap=False(代码/diff):保持 1 逻辑行=1 物理行,由 #fpbody
        横向滚动查看超宽行,不再硬截断。"""
        from rich.text import Text as _RText
        src = code or ""
        if not src:
            return _RText("")
        try:
            from pygments.lexers import get_lexer_by_name
            try:
                _lex = get_lexer_by_name(str(lexer or "text").lower(),
                                         stripnl=False, ensurenl=False)
            except Exception:
                _lex = get_lexer_by_name("text", stripnl=False, ensurenl=False)
            if type(_lex).__name__ == "TextLexer":
                # 纯文本(.txt / requirements 等)没有 token 语法色:给 # 开头的注释行
                # 一个轻量注释样式,截图里注释/配置项不再是同一种灰。
                line_parts = []
                for raw in src.split("\n"):
                    if raw.lstrip().startswith("#"):
                        line_parts.append([(raw, "italic " + _pal["comment"])])
                    elif raw:
                        line_parts.append([(raw, "")])
                    else:
                        line_parts.append([])
                if len(line_parts) > 1 and not line_parts[-1] and src.endswith("\n"):
                    line_parts.pop()
            else:
                line_parts = [[]]
                for _ttype, val in _lex.get_tokens(src):
                    if not val:
                        continue
                    _st = _code_token_style(_ttype)
                    parts = val.split("\n")
                    for i, part in enumerate(parts):
                        if i:
                            line_parts.append([])
                        if part:
                            line_parts[-1].append((part, _st))
                # 末尾换行不额外造一个空行号(与编辑器/旧 Syntax 观感一致)
                if len(line_parts) > 1 and not line_parts[-1] and src.endswith("\n"):
                    line_parts.pop()
        except Exception:
            line_parts = [[(ln, "")] for ln in src.split("\n")]
        def _wrap_frags(frags, limit):
            """把一行 fragments [(text, style)] 按显示列宽折成多行(尽量在空格处断行)。"""
            try:
                from wchat_py.render import display_width as _dw
            except Exception:
                _dw = lambda t: len(str(t or ""))
            chars = []
            for text_part, st in frags:
                for ch in text_part:
                    chars.append((ch, st))
            if not chars:
                return [[]]
            out_lines = []
            start, n = 0, len(chars)
            while start < n:
                i, w, last_space = start, 0, -1
                while i < n:
                    ch, _st = chars[i]
                    cw = _dw(ch)
                    if w + cw > limit and i > start:
                        break
                    if ch == " ":
                        last_space = i
                    w += cw
                    i += 1
                if i < n and last_space > start:
                    end = last_space
                    nxt = last_space + 1
                    while nxt < n and chars[nxt][0] == " ":
                        nxt += 1
                else:
                    end, nxt = i, i
                seg = chars[start:end]
                line = []
                for ch, st in seg:
                    if line and line[-1][1] == st:
                        line[-1] = (line[-1][0] + ch, st)
                    else:
                        line.append((ch, st))
                out_lines.append(line)
                if nxt <= start:
                    nxt = start + 1
                start = nxt
            return out_lines or [[]]

        render_lines = []
        if wrap and width:
            limit = max(12, int(width) - 5)
            for i, parts in enumerate(line_parts):
                frags = [(t, st or _CODE_TEXT_COLOR) for t, st in parts]
                if not frags:
                    render_lines.append(([], i + 1))
                    continue
                for vi, vparts in enumerate(_wrap_frags(frags, limit)):
                    render_lines.append((vparts, (i + 1) if vi == 0 else None))
        else:
            render_lines = [(parts, i + 1) for i, parts in enumerate(line_parts)]
        out = _RText()
        for idx, (parts, num) in enumerate(render_lines):
            if idx:
                out.append("\n")
            if num is None:
                out.append("     ", style=_CODE_GUTTER_COLOR)
            else:
                out.append("%4d " % num, style=_CODE_GUTTER_COLOR)
            for text_part, st in parts:
                if st:
                    out.append(text_part, style=st)
                else:
                    out.append(text_part, style=_CODE_TEXT_COLOR)
        return out

    class _CodeStatic(Static):
        """可选中复制的代码/文本显示件。
        - 传 code+lexer:按控件宽度渲成 Text(可选中);宽度变化时重渲。
        - 传 text(现成 Text,如 diff 已拼好的块):直接显示。
        get_selection 剥掉每行左侧的**行号列**(用户实报:复制时把行号也带上了)。"""

        def __init__(self, code=None, lexer="text", *, text=None, width=None, wrap=False, **kw):
            self._code = code
            self._lexer = lexer or "text"
            self._wrap = bool(wrap)
            self._pre_text = text is not None
            self._rendered_w = -1
            self._base_text = None   # 未高亮的原始 Text(搜索高亮基于它重建,避免高亮累积)
            super().__init__("", **kw)
            # 禁止软换行:保证"1 逻辑行 = 1 物理行"。否则长行折行后逻辑行号≠物理行号,
            # 搜索的 scroll_to(y=逻辑行) 会滚到错误位置(命中在视窗外→看起来"搜不到")。
            # 与静态视图一致(其 _syntax_to_text 已按固定宽度折/裁好,本就是 1:1)。
            try:
                self.styles.text_wrap = "nowrap"
                self.styles.text_overflow = "clip"
                self.styles.height = "auto"
                # wrap=True(说明文本):按容器宽度手动折行,控件占满宽;
                # wrap=False(代码/diff):自动宽度 + 容器横向滚动,避免长行被硬截断
                self.styles.width = "100%" if self._wrap else "auto"
            except Exception:
                pass
            try:
                if text is not None:
                    self._base_text = text
                    self.update(text)
                else:
                    # 调用方若已知预览区宽度(切文件时 body.size.width 稳定),直接按它渲一次,
                    # 后续 on_resize 因 _rendered_w 已等于该宽度而**不再重渲** —— 避免"先按
                    # 兜底100渲、再按真实宽度重渲"造成的布局二次变化(它会抖动滚动/清理时序,
                    # 实测让"换文件滚动归零""快速切图片"等用例 flaky)。
                    _w = int(width) if width else 100
                    self._base_text = _syntax_to_text(self._code or "", self._lexer, _w,
                                                      wrap=self._wrap)
                    self.update(self._base_text)
                    self._rendered_w = _w if width else -1
            except Exception:
                pass

        def _reflow(self):
            if self._pre_text:
                return
            try:
                w = self.content_size.width or self.size.width or 0
                if w <= 0 or w == self._rendered_w:
                    return
                self._rendered_w = w
                self._base_text = _syntax_to_text(self._code or "", self._lexer, w,
                                                  wrap=self._wrap)
                self.update(self._base_text)
            except Exception:
                pass

        def on_mount(self):
            # 只同步重渲一次(兜底宽度 100 已能显示,on_resize 会按真实宽度补渲)。
            # 不用 call_after_refresh:异步重渲在快速切换预览文件时与 remove_children/mount
            # 竞态,会让旧内容残留、滚动时序乱(实测偶发)。
            self._reflow()

        def on_resize(self, event):
            self._reflow()

        def get_selection(self, selection):
            # 剥掉行号列(行首「空格+数字+空格」);同时去行尾补白(定宽渲染会带尾空格)。
            # 删/增行保留 +/- 前缀(行号之后),便于粘贴后仍看得出哪里增删。
            res = super().get_selection(selection)
            if res is None:
                return None
            text, ending = res
            import re as _re
            out = []
            for ln in text.split("\n"):
                ln = _re.sub(r"^\s*\d+ ", "", ln)
                out.append(ln.rstrip())
            return "\n".join(out), ending

        def find_all(self, term):
            """返回 term 在本块文本里所有命中的字符区间 [(start,end)...](忽略大小写)。"""
            try:
                if not term or self._base_text is None:
                    return []
                low = self._base_text.plain.lower()
                t = term.lower()
                out = []
                i = low.find(t)
                while i >= 0:
                    out.append((i, i + len(t)))
                    i = low.find(t, i + len(t))
                return out
            except Exception:
                return []

        def render_matches(self, matches, current=None):
            """按给定命中区间重绘:current 之外的命中淡黄底,current 亮黄底(醒目)。
            matches 传空则恢复原始文本。"""
            try:
                if self._base_text is None:
                    return
                if not matches:
                    self.update(self._base_text)
                    return
                hi = self._base_text.copy()
                for k, (s, e) in enumerate(matches):
                    if current is not None and k == current:
                        hi.stylize("bold black on yellow", s, e)
                    else:
                        hi.stylize("on " + _pal["search_hit_bg"], s, e)   # 淡黄底(非当前命中)
                self.update(hi)
            except Exception:
                pass

        def clear_highlight(self):
            """恢复未高亮的原始文本。"""
            try:
                if self._base_text is not None:
                    self.update(self._base_text)
            except Exception:
                pass

        def line_of_offset(self, offset):
            """字符 offset → 行号(0 基)。本块不软换行,1 逻辑行=1 物理行。"""
            try:
                return self._base_text.plain[:offset].count("\n")
            except Exception:
                return 0

    class ActivityBlock(Vertical):
        """极简模式的可点击活动折叠块(替代原来只会变字的纯状态 Static)。

        - 折叠态只显示原有状态头(跑马灯/倒计时/处理完成);有隐藏内容时行首加 ▸，
          点击头行展开；
        - 展开态按真实到达顺序交错显示「思考摘要 + 工具调用横幅/状态摘要」(不改变 tf=1/2)；
          思考每段只显示首个非空行(超宽截断/后续行丢弃并补 …)；
        - 头行【处理中/处理完成】在 stream box **外面**,只有展开的明细套圆角灰框:
          宽 100%、上限 96 列;明细框内容区最高 14 行(含边框总高 16,加头行共 17);
          超出由明细区原生竖向滚动(滚轮/滚动条均可,滚动条用与内容区一致的中性灰),
          头行固定不动、始终可点收起；
        - 运行中展开时自动跟随到最底部;用户手动上滚后暂停跟随,滚回底部恢复;
          处理完成后首次展开从顶部看完整记录;
        - 折叠时隐藏明细**不进入 .content**：现有 tests 按子件 .content 断言"极简下
          思考/工具不可见"仍成立；展开后才拼进可见 renderable。
        - 点击仅认头行(展开时 event.y==0)，避免点/选明细区误收起。
        - ⚠ 本类方法名避开 Textual 内部钩子：Widget 的 `_compose()` / `_render_content()`
          被框架调用做布局与屏幕渲染；覆盖它们会让控件在真终端完全不画(测试只读
          .content 还发现不了)。所以拼文本方法刻意叫 `_build_text()`。
        """

        # 排版常量必须与 CSS 同步:
        # 外宽上限 96 列;展开明细框左右边框 2 + 内边距 2 + 明细滚动条 1 = 5 列装饰。
        _MAX_COLS = 96
        _CHROME_COLS = 5

        def __init__(self, header, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._header = header if isinstance(header, Text) else Text(str(header or ""))
            self._items = []              # 按真实到达顺序:["thought", 连续文本] / ["log", 原始写入]
            self._expanded = False
            self._has_detail = False
            self._needs_refresh = False
            self._live = True             # 创建即当前「正在处理中」块;flip_done 时 mark_done()
            self._interrupted = False
            self._detail_scroll = None
            self._head_widget = Static(self._header_line(), classes="activity-head")
            self._body_widget = Static("", classes="activity-body")

        def compose(self):
            yield self._head_widget
            with VerticalScroll(classes="activity-detail") as _sc:
                self._detail_scroll = _sc
                yield self._body_widget

        @property
        def content(self):
            """保持旧 ActivityBlock(Static).content 契约：返回当前逻辑全文(不截屏)。"""
            return self._build_text()

        def set_header(self, header):
            self._header = header if isinstance(header, Text) else Text(str(header or ""))
            self._refresh()

        def mark_done(self):
            """处理中 → 处理完成:后续不再自动跟随(展开旧块从顶部看)。"""
            self._live = False

        def mark_interrupted(self):
            """处理中 → 任务中断:停止自动跟随,语义上与正常完成区分。"""
            self._live = False
            self._interrupted = True

        def add_thought(self, s):
            if not s:
                return
            # 连续思考增量并成一段(同一段只占一行摘要);工具日志插进来后另起一段,
            # 这样展开时严格保持「思考/工具调用」在模型里的实际先后顺序。
            if self._items and self._items[-1][0] == "thought":
                self._items[-1][1] += str(s)
            else:
                self._items.append(["thought", str(s)])
            self._note_detail()

        def add_log(self, s):
            if not s:
                return
            self._items.append(["log", str(s)])
            self._note_detail()

        def _note_detail(self):
            if not self._has_detail:
                self._has_detail = True
                if not self._expanded:
                    self._refresh()          # 折叠态只需把行首 ▸ 画出来
            elif self._expanded:
                self._needs_refresh = True   # 展开态合并到 _drain 一轮后刷新，避免每个增量都重排

        def flush_refresh(self):
            """刷新展开明细。返回是否真的刷新了(供外层决定是否需要贴底滚动)。"""
            if not self._needs_refresh:
                return False
            self._needs_refresh = False
            follow = self._expanded and self._live and self._at_bottom()
            self._refresh()
            if follow:
                self._scroll_bottom_later()
            return True

        def _at_bottom(self):
            """明细区当前是否在底部(内容未溢出时也视为在底部)。"""
            try:
                d = self._detail_scroll
                if d is None or d.max_scroll_y <= 0:
                    return True
                return int(d.scroll_y) >= int(d.max_scroll_y) - 1
            except Exception:
                return True

        def _scroll_bottom_later(self):
            """等新内容布局算完再滚到底,避免 max_scroll_y 还是旧值。"""
            try:
                if self._detail_scroll is not None:
                    self.call_after_refresh(
                        lambda: self._detail_scroll.scroll_end(animate=False))
            except Exception:
                pass

        @classmethod
        def _budget(cls, prefix_width=0):
            """一行可用宽度:内容区宽度与 96 列外宽取小,扣明细框边框/内边距/滚动条。"""
            try:
                from wchat_py.render import term_cols as _tc
                base = int(_tc())
            except Exception:
                base = 80
            base = min(base, cls._MAX_COLS)
            return max(8, base - cls._CHROME_COLS - int(prefix_width or 0))

        @classmethod
        def _thought_summary(cls, text):
            """思考只展示一行(对齐 tf=1 的 `▸ 首行…`):首非空行压空白、超宽截断、后续行丢弃。"""
            raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
            first, more = "", False
            for ln in raw.split("\n"):
                s = " ".join(ln.split())
                if not s:
                    continue
                if not first:
                    first = s
                else:
                    more = True
                    break
            if not first:
                return ""
            try:
                from wchat_py.render import ellipsis as _ell, display_width as _dw
                limit = cls._budget(_dw("▸ "))    # 行首 `▸ ` 两列
                if _dw(first) > limit:
                    return _ell(first, limit)
            except Exception:
                pass
            return first + ("…" if more else "")

        def _header_line(self):
            out = Text()
            if self._has_detail:
                out.append("▾ " if self._expanded else "▸ ", style=_pal["faint"])
            out.append_text(self._header)
            return out

        def _detail_lines(self):
            out = Text()
            first_detail = True
            for kind, val in self._items:
                if kind == "thought":
                    one = self._thought_summary(val)
                    if not one:
                        continue
                    if not first_detail:
                        out.append("\n\n")          # 与上一块之间留空行(tf=1 的 .blk 间距)
                    out.append("▸ ", style=_pal["faint"])
                    out.append(one, style=_pal["faint"])
                    first_detail = False
                else:
                    raw_all = str(val).replace("\r", "")
                    # 与 _drain 的 tf=1 同一判据:工具块续行(└─ / │)紧跟横幅不空行；
                    # 新工具横幅/思考块之间空一行。
                    _cont = ("└─" in raw_all) or ("│" in raw_all)
                    lines = [ln for ln in raw_all.split("\n") if ln.strip()]
                    if not lines:
                        continue
                    if not first_detail and not _cont:
                        out.append("\n")
                    for ln in lines:
                        # 工具摘要在 tf=1 里本来就是整行(宽度按 term_cols 预截断)；这里不再加缩进
                        # (多 2 列会把末尾 … 挤到下一行)。再兜底按显示宽度硬截一次，保证绝不折行。
                        try:
                            from wchat_py.render import display_width as _dw, _fit as _fit_s
                            maxw = self._budget(0)
                            if _dw(ln) > maxw:
                                ln = _fit_s(ln, max(1, maxw - 1)) + "\033[0m…"
                        except Exception:
                            pass
                        if not (first_detail and out.plain == ""):
                            out.append("\n")
                        out.append_text(Text.from_ansi(ln))
                    first_detail = False
            return out

        def _build_text(self):
            out = self._header_line()
            if self._expanded:
                detail = self._detail_lines()
                if detail.plain:
                    out.append("\n")
                    out.append_text(detail)
            return out

        def _refresh(self):
            try:
                self._head_widget.update(self._header_line())
                self._body_widget.update(self._detail_lines() if self._expanded else Text())
                self.set_class(self._expanded, "expanded")
            except Exception:
                pass

        def on_click(self, event):
            if not self._has_detail:
                return
            try:
                if self._expanded:
                    # 只认头行:点击落在明细滚动区里时不误收起。
                    # 用 screen_y 与明细区屏幕行比较(不依赖有无边框的本地 y 偏移)。
                    sy = getattr(event, "screen_y", None)
                    d = self._detail_scroll
                    if sy is not None and d is not None:
                        if int(sy) >= int(d.region.y):
                            return
                    elif int(getattr(event, "y", 0) or 0) > 0:
                        return
            except Exception:
                pass
            try:
                event.stop()
            except Exception:
                pass
            expanding = not self._expanded
            self._expanded = expanding
            self._needs_refresh = False
            self._refresh()
            if self._detail_scroll is not None:
                if expanding and self._live:
                    self._scroll_bottom_later()
                else:
                    try:
                        self._detail_scroll.scroll_home(animate=False)
                    except Exception:
                        pass

    class HintGroup(Static):
        """连续多条 ✓ 系统提示的折叠摘要:
        · 单条:原样显示一行弱灰斜体;
        · 多条:折叠成「最新一条 · 另 N 条」,点击展开查看全部条;
        · 不打断正文阅读节奏,同时保留最新反馈。"""
        def __init__(self, lines, **kw):
            self._lines = list(lines or [])
            self._expanded = False
            super().__init__("", **kw)
            self._refresh()

        def set_lines(self, lines):
            self._lines = list(lines or [])
            self._refresh()

        def _refresh(self):
            t = Text()
            base = "italic " + _pal["faint"]
            if len(self._lines) <= 1:
                t.append(self._lines[0] if self._lines else "", style=base)
                self.set_class(False, "multi")
            elif self._expanded:
                t.append("▾ 系统提示 · %d 条" % len(self._lines), style=_pal["faint"])
                for ln in self._lines:
                    t.append("\n  " + ln, style=base)
                self.set_class(True, "multi")
            else:
                t.append("▸ " + self._lines[-1], style=base)
                t.append("  · 另 %d 条" % (len(self._lines) - 1), style=_pal["faint"])
                self.set_class(True, "multi")
            try:
                self.update(t)
            except Exception:
                pass

        def on_click(self, event):
            if len(self._lines) <= 1:
                return
            try:
                event.stop()
            except Exception:
                pass
            self._expanded = not self._expanded
            self._refresh()

    # handle_line 是否接受第 5 个参数(poll_pending):据此决定要不要把轮内补充消息的取件器传进去。
    # 保持向后兼容——旧的 4 参 handle_line(tests 里那种)照旧调用,不会 TypeError。
    try:
        _sig = inspect.signature(handle_line)
        _has_var = any(p.kind == p.VAR_POSITIONAL for p in _sig.parameters.values())
        _npos = len([p for p in _sig.parameters.values()
                     if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
        _hl_takes_poll = _has_var or _npos >= 5
    except (TypeError, ValueError):
        _hl_takes_poll = False

    # ---- 输入框:多行 TextArea,回车发送/续行,Ctrl+F 选文件 ----
    class ChatInput(TextArea):
        BINDINGS = [
            Binding("enter", "submit_or_continue", "发送", priority=True),
            # Shift+Enter = 换行(对非程序员更直观)。依赖终端用 Kitty 键盘协议把
            # Shift+Enter 与 Enter 区分开(Textual 启动时已发 disambiguate 序列);
            # 终端不支持时它会退化成普通 Enter(提交)——所以下面仍保留"行尾 \ + 回车"
            # 作为**全终端通用**的续行兜底,二者并存、不冲突。
            Binding("shift+enter", "insert_newline", "换行", priority=True),
            Binding("ctrl+f", "pick_file", "选文件"),
            Binding("ctrl+v", "paste_image", "粘贴图片"),
            Binding("ctrl+g", "paste_image", "粘贴图片"),
        ]

        class Submitted(Message):
            def __init__(self, value):
                self.value = value
                super().__init__()

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            # 多行粘贴折叠:占位令牌 → 粘贴全文(提交前换回)。超过一行就折叠成
            # `📋 [已粘贴 N 行文本内容]`,内容存侧表、提交时换回。如实粘贴会把输入框撑爆、
            # 上下已输入的内容被顶走,故折叠。
            self._pastes = {}
            self._paste_seq = 0
            # 图片短占位映射: hidden_mark(\u200b*N) -> {path,name,source}
            # 输入框只显示 📋 [图N] / 📋 [图N] abc.png;真实路径不外露,提交前原地还原为
            # 旧的 📋 [图片] <路径> 占位行(parse_placeholders_full 协议不变)。
            self._img_tokens = {}
            self._img_seq = 0
            self._syncing_img = False
            # 文件短占位映射: 与图片同一套 —— 显示 📋 [文件N] name / 📋 [跳过N] name,
            # 真实路径藏在这里,提交前原位还原成旧 📋 [文件]/[跳过] path 协议。
            self._file_tokens = {}
            self._file_seq = 0
            self._syncing_file = False

        async def _on_key(self, event):
            """`/` 菜单打开时把 ↑↓/Esc/Tab 抢过来(焦点始终留在输入框,绝不让 OptionList 抢焦点)。
            Enter **不**在这里拦:它有 priority 绑定,直接落到 action_submit_or_continue(见那里)。
            实测(Textual 8.2.8):enter 的 priority 绑定不进 _on_key;up/down/escape/tab 会进,
            event.stop() 后 TextArea 不再移动光标 / 不插 Tab。"""
            app = getattr(self, "app", None)
            if app is not None and getattr(app, "_slash_is_open", lambda: False)():
                k = event.key
                if k == "up":
                    app._slash_move(-1); event.stop(); event.prevent_default(); return
                if k == "down":
                    app._slash_move(1); event.stop(); event.prevent_default(); return
                if k == "escape":
                    app._slash_back(); event.stop(); event.prevent_default(); return
                if k == "tab":
                    app._slash_accept(); event.stop(); event.prevent_default(); return
            await super()._on_key(event)

        async def _on_paste(self, event):
            """终端粘贴(含括号粘贴):单行原样插入;**多行折叠成一行占位** `📋 [已粘贴 N 行文本内容]`,
            全文存 `self._pastes`,提交时由 `_restore_pastes` 换回。占位行带零宽标记 ⇒ 复用一个退格
            即可整行删除(与图片/文件占位同一套原子删除)。

            ⚠ 必须自己清空 `event.text`(见下方注释):Textual 的 `_get_dispatch_methods` 会**遍历整个
            MRO**,对每个类 `__dict__` 里的 `_on_paste` 各调一次(ChatInput 的 + TextArea 基类的),
            不是只调最派生的那个。基类 `_on_paste` 会用 `event.text` 把原文再插一遍 → 占位+原文双写。"""
            if self.read_only:
                return
            data = (getattr(event, "text", "") or "").replace("\r\n", "\n").replace("\r", "\n")
            # 关键:先记下 data,再把 event.text 清空 —— 随后按 MRO 还会跑 TextArea 基类的 `_on_paste`,
            # 它读 event.text(现已空)→ `_replace_via_keyboard("")` 是空操作,不会再插原文。
            try:
                event.text = ""
            except Exception:
                pass
            if data == "":
                # 空粘贴 = 剪贴板无文本、很可能装的是**图片**(终端把图片粘贴过来时就是空文本)。
                # 非 TUI 输入框正是这个约定(Keys.BracketedPaste data==""→嗅探剪贴板图片)。
                # 关键:WSL2 的 Windows Terminal 等会把 Ctrl+V 在**终端层**接管成"粘贴",app 收不到
                # ctrl+v 键 → action_paste_image 永远不触发,只能靠这条空粘贴路径去抓图,否则按了没反应。
                try:
                    self.action_paste_image()
                except Exception:
                    pass
                return
            # 拖拽/复制进来的本地文件路径 → 图片走缩略图栏,其他文件仍插入占位行
            try:
                from wchat_py import repl as _repl0
                _paths = _repl0.paste_file_paths(data)
            except Exception:
                _paths = []
            if _paths:
                try:
                    self._attach_paths(_paths)
                except Exception:
                    pass
                try:
                    self.focus()
                except Exception:
                    pass
                return
            if "\n" not in data:
                # 单行:自己插(不再 await super(),否则会与 MRO 里的基类 _on_paste 各插一遍)。
                r = self._replace_via_keyboard(data, *self.selection)
                if r:
                    self.move_cursor(r.end_location)
                    self.focus()
                return
            # 末尾的 \n 是粘贴终止符非内容(与旧流/非 TUI 一致,剥一个)
            if data.endswith("\n"):
                data = data[:-1]
            n_lines = data.count("\n") + 1
            self._paste_seq += 1
            # 令牌尾部拼 N 个零宽空格作**唯一标记**(同非 TUI):提交时按整串换回,多次同规模
            # 粘贴互不混淆;末尾标记也让 _placeholder_rows 认出这一行、退格整行删除。
            token = "📋 [已粘贴 %d 行文本内容]" % n_lines + self._PH_MARK * self._paste_seq
            self._pastes[token] = data
            try:
                self._insert_placeholder_line(token)
            except Exception:
                pass

        def _restore_pastes(self, text):
            """提交前把占位令牌换回粘贴全文(逐串精确替换,与非 TUI 同法)。
            占位被部分编辑过→令牌匹配不上,原样留下(与非 TUI 同样的已知边界)。"""
            for token, content in self._pastes.items():
                if token in text:
                    text = text.replace(token, content)
            return text

        def action_insert_newline(self):
            """Shift+Enter:在当前光标处插入一个换行(多行输入),不提交。"""
            try:
                self.insert("\n")
            except Exception:
                pass

        def action_submit_or_continue(self):
            # `/` 菜单打开时,Enter 的语义是"选中当前高亮项",不是发送。Enter 的 priority 绑定
            # 直接落到这里(不进 _on_key),所以必须在这拦。
            app = getattr(self, "app", None)
            if app is not None and getattr(app, "_slash_is_open", lambda: False)() and app._slash_accept():
                return
            text = self.text
            row, _col = self.cursor_location
            lines = text.split("\n")
            cur = lines[row] if row < len(lines) else ""
            # 行尾 `\` + 回车 = 续行(吃掉那个反斜杠,换到下一行)。这是**全终端通用**的
            # 换行兜底(不依赖终端把 Shift+Enter 报成独立按键),与上面的 Shift+Enter 并存。
            if row == len(lines) - 1 and cur.rstrip().endswith("\\"):
                lines[row] = cur.rstrip()[:-1]
                self.text = "\n".join(lines) + "\n"
                try:
                    self.cursor_location = (len(lines), 0)
                except Exception:
                    pass
                return
            text = self._expand_img_tokens(text)   # 短图片占位 → 旧 📋 [图片] path(原位、保序)
            text = self._expand_file_tokens(text)  # 短文件占位 → 旧 📋 [文件]/[跳过] path
            text = self._restore_pastes(text)      # 粘贴占位 → 全文(在清空前、投递前换回)
            self._pastes.clear()                   # 已提交:不再长期占用内存保存大段粘贴全文
            self._img_tokens.clear()
            self._img_seq = 0
            self._file_tokens.clear()
            self._file_seq = 0
            self.text = ""
            try:
                app = getattr(self, "app", None)
                if app is not None and hasattr(app, "_sync_attachments_from_text"):
                    app._sync_attachments_from_text("")
            except Exception:
                pass
            try:
                self.cursor_location = (0, 0)
            except Exception:
                pass
            self.post_message(self.Submitted(text))

        # 占位行(选中的文件/粘贴的图片)以零宽空格 U+200B 结尾作**原子标记**:退格/删除
        # 碰到占位行任意位置都整行删除,而不是一个字符一个字符删。否则用户想撤掉一张
        # "选中/粘贴"的图,得按几十下退格(实测)。
        _PH_MARK = "\u200b"

        def _placeholder_rows(self):
            """当前文本里所有占位行(含零宽标记)的行号集合。"""
            return {i for i, ln in enumerate(self.text.split("\n")) if self._PH_MARK in ln}

        def _insert_placeholder_line(self, line):
            """插入一行占位(带零宽标记 + 换行),且保证它**独占一行**:
            光标所在行已有内容时先补一个换行,否则占位会和正文挤在同一行 —— 那样
            整行会被当字面文本提交、图片丢失,原子删除也失效。"""
            if not line.endswith(self._PH_MARK):
                line = line + self._PH_MARK
            row, _col = self.cursor_location
            lines = self.text.split("\n")
            line_before = lines[row] if row < len(lines) else ""
            if line_before:
                self.insert("\n" + line + "\n")
            else:
                self.insert(line + "\n")

        def _delete_row(self, row):
            """整行删除第 row 行(连同它的换行);返回是否执行。"""
            lines = self.text.split("\n")
            if row < 0 or row >= len(lines):
                return False
            if row < len(lines) - 1:
                start, end = (row, 0), (row + 1, 0)     # 本行内容 + 行尾换行
                dest = (row, 0)
            else:                                        # 末行:本行内容 + 与上一行间的换行
                start = (row - 1, len(lines[row - 1])) if row > 0 else (0, 0)
                end = (row, len(lines[row]))
                dest = (row - 1, len(lines[row - 1])) if row > 0 else (0, 0)
            try:
                self.delete(start, end, maintain_selection_offset=False)
                self.move_cursor(dest)
            except Exception:
                return False
            return True

        def _atomic_delete(self, forward=False):
            """退格/删除时的占位感知:若删除点紧邻占位行,整行删掉;否则返回 False
            让默认逐字符删除接手。返回 True 表示已整行删除、调用方应吞掉该按键。"""
            sel = self.selection
            if not sel.is_empty:
                return False                             # 有选区:交给默认删除(删选区)
            rows = self._placeholder_rows()
            if not rows:
                return False
            row, col = self.cursor_location
            lines = self.text.split("\n")
            if not forward:
                # 退格:光标在占位行内(含行尾) → 删本行;光标在下一行行首 → 删上一行(占位)
                if row in rows and col > 0:
                    return self._delete_row(row)
                if col == 0 and (row - 1) in rows:
                    return self._delete_row(row - 1)
            else:
                # 前向删除:光标在占位行内 → 删本行;光标在行尾且下一行是占位 → 删下一行
                if row in rows and col < len(lines[row]):
                    return self._delete_row(row)
                if row + 1 in rows and col >= len(lines[row]):
                    return self._delete_row(row + 1)
            return False

        @staticmethod
        def _short_display_name(name, limit=24):
            name = str(name or "?")
            try:
                from wchat_py.render import display_width as _dw, ellipsis as _ell
            except Exception:
                _dw = lambda t: len(str(t or "")); _ell = lambda t, n: str(t or "")[:max(0, int(n))]
            if _dw(name) <= limit:
                return name
            root, ext = os.path.splitext(name)
            if _dw(ext) + 1 >= limit:
                return _ell(name, limit)
            return _ell(root, max(1, limit - _dw(ext))) + ext

        def _img_line_info(self, line):
            """识别新短占位行: 可见前缀 + 隐藏零宽标记(​*N) -> {mark, info}。"""
            try:
                s = str(line or "")
                m = re.match(r"^([^\u200b]*)(\u200b+)$", s)
                if not m:
                    return None
                vis, mark = m.group(1), m.group(2)
                if not re.match(r"^📋 \[图\d+\](?: .*)?$", vis):
                    return None
                info = self._img_tokens.get(mark)
                if info is None:
                    return None
                return {"mark": mark, "visible": vis, "info": info}
            except Exception:
                return None

        def _img_display(self, index, info):
            """第 index 个图片的可见短占位(不含隐藏标记):剪贴板图不露随机文件名。"""
            if info.get("source") == "clip":
                return "📋 [图%d]" % (index + 1)
            name = info.get("name") or os.path.basename(str(info.get("path") or ""))
            return "📋 [图%d] %s" % (index + 1, self._short_display_name(name))

        def _current_img_entries(self):
            out = []
            for i, ln in enumerate(self.text.split("\n")):
                d = self._img_line_info(ln)
                if d is not None:
                    out.append((i, d))
            return out

        def _prune_img_tokens(self):
            live = {d["mark"] for _, d in self._current_img_entries()}
            for k in list(self._img_tokens):
                if k not in live:
                    self._img_tokens.pop(k, None)
            if not self._img_tokens:
                self._img_seq = 0

        def _renumber_img_placeholders(self):
            """按文本中出现顺序重排短占位里的 图N 编号(增删/移动后与缩略图/【图N】一致)。"""
            if getattr(self, "_syncing_img", False):
                return
            try:
                lines = self.text.split("\n")
                entries = []
                for i, ln in enumerate(lines):
                    d = self._img_line_info(ln)
                    if d is not None:
                        entries.append((i, d))
                changed = False
                for idx, (li, d) in enumerate(entries):
                    new_line = self._img_display(idx, d["info"]) + d["mark"]
                    if lines[li] != new_line:
                        lines[li] = new_line
                        changed = True
                if changed:
                    self._syncing_img = True
                    try:
                        row, col = self.cursor_location
                        self.text = "\n".join(lines)
                        try:
                            self.cursor_location = (min(row, max(0, len(lines) - 1)), col)
                        except Exception:
                            pass
                    finally:
                        self._syncing_img = False
            except Exception:
                pass

        def _sync_img_tokens_after_change(self):
            if not getattr(self, "_syncing_img", False):
                self._prune_img_tokens()
                self._renumber_img_placeholders()
            try:
                self._sync_file_tokens_after_change()
            except Exception:
                pass

        def _image_paths_from_text(self, text=None):
            """按文本顺序返回图片真实路径(新短占位 + 兼容旧 📋 [图片] path 行)。"""
            txt = self.text if text is None else str(text)
            try:
                from wchat_py import repl as _repl
                pre = _repl._PLACE_IMG
            except Exception:
                _repl = None
                pre = "📋 [图片] "
            paths = []
            for ln in txt.split("\n"):
                d = self._img_line_info(ln)
                if d is not None:
                    p = d["info"].get("path")
                    if p:
                        paths.append(p)
                    continue
                if ln.rstrip("\u200b").startswith(pre):
                    try:
                        p = (_repl._placeholder_path(ln, pre) if _repl is not None
                             else ln.rstrip("\u200b")[len(pre):].strip())
                    except Exception:
                        p = ln.rstrip("\u200b")[len(pre):].strip()
                    if p:
                        paths.append(p)
            return paths

        def _image_line_rows(self):
            rows = []
            try:
                from wchat_py import repl as _repl
                pre = _repl._PLACE_IMG
            except Exception:
                pre = "📋 [图片] "
            for i, ln in enumerate(self.text.split("\n")):
                if self._img_line_info(ln) is not None or ln.rstrip("\u200b").startswith(pre):
                    rows.append(i)
            return rows

        def add_image_placeholder(self, path, source="file", name=None):
            """插入短图片占位(📋 [图N] / 📋 [图N] abc.png),真实路径只存隐藏映射表。"""
            try:
                path = os.path.abspath(os.path.expanduser(str(path)))
            except Exception:
                return False
            if not path:
                return False
            self._prune_img_tokens()
            for p in self._image_paths_from_text():
                try:
                    if os.path.abspath(os.path.expanduser(p)) == path:
                        return False
                except Exception:
                    if p == path:
                        return False
            self._img_seq += 1
            mark = self._PH_MARK * self._img_seq
            info = {"path": path,
                    "name": os.path.basename(path) or path,
                    "source": source}
            self._img_tokens[mark] = info
            display = self._img_display(len(self._current_img_entries()), info)
            try:
                self._insert_placeholder_line(display + mark)
            except Exception:
                self._img_tokens.pop(mark, None)
                return False
            self._renumber_img_placeholders()
            return True

        def _expand_img_tokens(self, text):
            """提交前把短占位还原成旧的 📋 [图片] <路径> 占位行(保持位置/顺序/解析协议不变)。"""
            try:
                from wchat_py import repl as _repl
                pre = _repl._PLACE_IMG
            except Exception:
                pre = "📋 [图片] "
            out = []
            for ln in str(text or "").split("\n"):
                d = self._img_line_info(ln)
                if d is not None:
                    out.append(pre + str(d["info"].get("path") or "") + self._PH_MARK)
                else:
                    out.append(ln)
            return "\n".join(out)

        def remove_image_placeholder(self, idx):
            """删除第 idx 个图片占位行(新短占位或旧路径占位兼容),并重排编号。"""
            rows = self._image_line_rows()
            if not (0 <= idx < len(rows)):
                return False
            ok = self._delete_row(rows[idx])
            if ok:
                self._prune_img_tokens()
                self._renumber_img_placeholders()
            return bool(ok)

        def clear_image_placeholders(self):
            """清空所有图片占位行与隐藏映射(测试/重置用)。"""
            keep = []
            changed = False
            for ln in self.text.split("\n"):
                if self._img_line_info(ln) is not None:
                    changed = True
                    continue
                keep.append(ln)
            # 兼容旧路径占位
            try:
                from wchat_py import repl as _repl
                pre = _repl._PLACE_IMG
            except Exception:
                pre = "📋 [图片] "
            keep2 = []
            for ln in keep:
                if ln.rstrip("\u200b").startswith(pre):
                    changed = True
                    continue
                keep2.append(ln)
            if changed:
                self.text = "\n".join(keep2)
            self._img_tokens.clear()
            self._img_seq = 0

        def _file_line_info(self, line):
            """识别短文件占位行: 📋 [文件N] / 📋 [跳过N] + 隐藏零宽标记 -> {mark, info}。"""
            try:
                s = str(line or "")
                m = re.match(r"^([^\u200b]*)(\u200b+)$", s)
                if not m:
                    return None
                vis, mark = m.group(1), m.group(2)
                if not re.match(r"^📋 \[(?:文件|跳过)\d+\](?: .*)?$", vis):
                    return None
                info = self._file_tokens.get(mark)
                if info is None:
                    return None
                return {"mark": mark, "visible": vis, "info": info}
            except Exception:
                return None

        def _file_kind_label(self, info):
            return "文件" if (info or {}).get("kind") != "skip" else "跳过"

        def _file_display(self, index, info):
            name = (info or {}).get("name") or os.path.basename(str((info or {}).get("path") or ""))
            return "📋 [%s%d] %s" % (
                self._file_kind_label(info), index + 1,
                self._short_display_name(name))

        def _current_file_entries(self):
            out = []
            for i, ln in enumerate(self.text.split("\n")):
                d = self._file_line_info(ln)
                if d is not None:
                    out.append((i, d))
            return out

        def _prune_file_tokens(self):
            live = {d["mark"] for _, d in self._current_file_entries()}
            for k in list(self._file_tokens):
                if k not in live:
                    self._file_tokens.pop(k, None)
            if not self._file_tokens:
                self._file_seq = 0

        def _renumber_file_placeholders(self):
            """按文本顺序重排 文件N / 跳过N 编号(增删/移动后与模型侧【文件N】一致)。"""
            if getattr(self, "_syncing_file", False):
                return
            try:
                lines = self.text.split("\n")
                entries = []
                for i, ln in enumerate(lines):
                    d = self._file_line_info(ln)
                    if d is not None:
                        entries.append((i, d))
                counters = {"file": 0, "skip": 0}
                changed = False
                for li, d in entries:
                    kind = "skip" if (d["info"].get("kind") == "skip") else "file"
                    idx = counters[kind]
                    counters[kind] += 1
                    new_line = self._file_display(idx, d["info"]) + d["mark"]
                    if lines[li] != new_line:
                        lines[li] = new_line
                        changed = True
                if changed:
                    self._syncing_file = True
                    try:
                        row, col = self.cursor_location
                        self.text = "\n".join(lines)
                        try:
                            self.cursor_location = (min(row, max(0, len(lines) - 1)), col)
                        except Exception:
                            pass
                    finally:
                        self._syncing_file = False
            except Exception:
                pass

        def _sync_file_tokens_after_change(self):
            if getattr(self, "_syncing_file", False):
                return
            self._prune_file_tokens()
            self._renumber_file_placeholders()

        def _file_paths_from_text(self, text=None):
            """按文本顺序返回文件真实路径(新短占位 + 兼容旧文件/跳过占位行)。"""
            txt = self.text if text is None else str(text)
            try:
                from wchat_py import repl as _repl
            except Exception:
                _repl = None
            paths = []
            for ln in txt.split("\n"):
                d = self._file_line_info(ln)
                if d is not None:
                    p = d["info"].get("path")
                    if p:
                        paths.append(p)
                    continue
                for pre in ("📋 [文件] ", "📋 [跳过] "):
                    if ln.rstrip("\u200b").startswith(pre):
                        try:
                            p = (_repl._placeholder_path(ln, pre) if _repl is not None
                                 else ln.rstrip("\u200b")[len(pre):].strip())
                        except Exception:
                            p = ln.rstrip("\u200b")[len(pre):].strip()
                        if p:
                            paths.append(p)
                        break
            return paths

        def add_file_placeholder(self, path, kind=None):
            """插入短文件占位(📋 [文件N] name / 📋 [跳过N] name),真实路径隐藏在映射表。"""
            try:
                from wchat_py import repl as _repl
                path = os.path.abspath(os.path.expanduser(str(path)))
            except Exception:
                return False
            if not path:
                return False
            self._prune_file_tokens()
            for p in self._file_paths_from_text():
                try:
                    if os.path.abspath(os.path.expanduser(p)) == path:
                        return False
                except Exception:
                    if p == path:
                        return False
            if kind not in ("file", "skip"):
                try:
                    kind = "file" if _repl._is_text_file(path) else "skip"
                except Exception:
                    kind = "skip"
            self._file_seq += 1
            mark = self._PH_MARK * self._file_seq
            info = {"path": path, "name": os.path.basename(path) or path, "kind": kind}
            self._file_tokens[mark] = info
            _idx = len([d for _, d in self._current_file_entries()
                        if ("skip" if d["info"].get("kind") == "skip" else "file") == kind])
            display = self._file_display(_idx, info)
            try:
                self._insert_placeholder_line(display + mark)
            except Exception:
                self._file_tokens.pop(mark, None)
                return False
            self._renumber_file_placeholders()
            return True

        def _expand_file_tokens(self, text):
            """提交前把短文件占位还原成旧 📋 [文件]/[跳过] <路径> 占位行(协议不变)。"""
            try:
                from wchat_py import repl as _repl
                pre_f, pre_s = _repl._PLACE_FILE, _repl._PLACE_SKIP
            except Exception:
                pre_f, pre_s = "📋 [文件] ", "📋 [跳过] "
            out = []
            for ln in str(text or "").split("\n"):
                d = self._file_line_info(ln)
                if d is not None:
                    pre = pre_s if d["info"].get("kind") == "skip" else pre_f
                    out.append(pre + str(d["info"].get("path") or "") + self._PH_MARK)
                else:
                    out.append(ln)
            return "\n".join(out)

        def clear_file_placeholders(self):
            keep = []
            changed = False
            for ln in self.text.split("\n"):
                if self._file_line_info(ln) is not None:
                    changed = True
                    continue
                keep.append(ln)
            if changed:
                self.text = "\n".join(keep)
            self._file_tokens.clear()
            self._file_seq = 0

        def _attach_paths(self, paths):
            """把选/拖进来的路径各插一行占位:图片用短占位(📋 [图N] 名字,路径隐藏),
            其他文件仍用文本占位行。去重覆盖新短占位、旧路径占位和已有附件。"""
            try:
                from wchat_py import repl as _repl
            except Exception:
                return
            seen = set()
            for ln in self.text.split("\n"):
                _plain = ln.replace(self._PH_MARK, "").replace("\u2060", "")
                for pre in (_repl._PLACE_IMG, _repl._PLACE_FILE, _repl._PLACE_SKIP):
                    if _plain.startswith(pre):
                        _v = _plain[len(pre):].strip()
                        try:
                            _v = os.path.abspath(os.path.expanduser(_v))
                        except Exception:
                            pass
                        seen.add(_v)
            for _fp in self._file_paths_from_text():
                try:
                    seen.add(os.path.abspath(os.path.expanduser(_fp)))
                except Exception:
                    pass
            for p in paths:
                try:
                    p = os.path.abspath(os.path.expanduser(str(p)))
                except Exception:
                    continue
                if not p or p in seen:
                    continue
                seen.add(p)
                try:
                    if _repl._is_image(p):
                        self.add_image_placeholder(p, source="file")
                    else:
                        self.add_file_placeholder(p)
                except Exception:
                    pass

        def action_delete_left(self):
            """退格:占位行整段删除(一次性)。默认行为逐字符删,用户实测删一张图要按几十下。"""
            if not self.read_only and self._atomic_delete(forward=False):
                return
            super().action_delete_left()

        def action_delete_right(self):
            """Delete 键:与退格对称的占位行整段删除。"""
            if not self.read_only and self._atomic_delete(forward=True):
                return
            super().action_delete_right()

        def action_pick_file(self):
            """Ctrl-F / 输入框左侧「+」:弹原生**多选**文件框。图片进缩略图栏,
            其他文件按原逻辑插入占位行;去重后回焦输入框。"""
            try:
                from wchat_py.repl import _pick_files
            except Exception:
                return
            try:
                paths = _pick_files()
            except Exception:
                paths = []
            if not paths:
                return
            try:
                self._attach_paths(paths)
            except Exception:
                pass
            try:
                self.focus()
            except Exception:
                pass

        def action_paste_image(self):
            """Ctrl+V/Ctrl+G:从系统剪贴板抓图片,插入 `📋 [图片] <路径>` 占位行。
            提交时 session 的 parse_placeholders 会把它读进 input_images(与 clipimg 同管线)。"""
            try:
                from wchat_py import clipimg as _cimg
                from wchat_py import repl as _repl
            except Exception:
                return
            try:
                clip_dir = _cimg.session_clip_dir()
            except Exception:
                ct = os.environ.get("CT_HOME") or os.path.join(
                    os.environ.get("HOME", ""), ".ct")
                clip_dir = os.path.join(ct, "clip", str(os.getpid()))
            try:
                path = _cimg._clip_image_file(clip_dir)
            except Exception:
                path = None
            if path:
                try:
                    # 剪贴板截图用无文件名短占位(📋 [图N]);路径存隐藏映射表
                    self.add_image_placeholder(path, source="clip")
                except Exception:
                    pass
            else:
                try:
                    self.app.bell()
                except Exception:
                    pass
                try:
                    self.app._mount(Text("（未检测到剪贴板图片，或读取失败；可直接把图片文件拖入或点 ＋ 选择）",
                                         style=_pal["faint"]), sep=False, force_scroll=True)
                except Exception:
                    pass

    class CloseX(Static):
        """弹窗右上角的 `×`:点击**等价按 Esc**(关闭/取消)。

        语义与 Esc 严格一致,不另立一套:动作全部落到 screen 的 `action_cancel()`
        (`ConfirmModal` 把 Esc 定义成"否",所以它自己覆写 action_cancel → dismiss(False))。
        `-simplest`/窄屏都用得到,故不依赖任何可选组件。
        """

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.screen.action_cancel()
            except Exception:
                # 兜底:screen 没实现 action_cancel 时按"取消"处理(绝不静默什么都不做)
                try:
                    self.screen.dismiss(None)
                except Exception:
                    pass

    def _dialog_title(title):
        """统一弹窗标题:紫色 ▍ 标记 + 亮色粗体标题(颜色由 .title CSS 给)。"""
        t = Text()
        t.append("▍ ", style="bold " + _pal["accent"])
        t.append(str(title or ""), style="bold")
        return t

    def _dialog_divider():
        """弹窗内部分隔线:一条弱灰横线(由 CSS 裁到内容宽度)。"""
        return Static(Text("─" * 120), classes="dlgdivider")

    class AttachmentDelete(Static):
        """缩略图底栏「× 删除」宽按钮(6 列点击区);只删该附件,不冒泡到 tile。"""
        def __init__(self, tile, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._tile = tile

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self._tile.action_remove()
            except Exception:
                pass

    class AttachmentTile(Vertical):
        """输入框图片附件缩略图(9×3 格 + 底部编号/删除行)。
        单击选中并聚焦;双击(Click.chain>=2)或 Enter/o 放大预览;Del/Backspace 删除。
        缩略图不可用时降级为「[图N] 宽×高」文字 chip。"""
        can_focus = True
        BINDINGS = [
            ("enter", "open_preview", "放大"),
            ("o", "open_preview", "放大"),
            ("delete", "remove", "删除"),
            ("backspace", "remove", "删除"),
        ]

        def __init__(self, app, index, att, **kw):
            super().__init__(**kw)
            self._app_ref = app
            self._index = index
            self._att = att
            if getattr(app, "_att_sel", -1) == index:
                self.add_class("selected")

        def compose(self):
            att = self._att or {}
            thumb = att.get("thumb")
            yielded_img = False
            if thumb is not None:
                try:
                    yield _make_textual_image(thumb, classes="att-thumb")
                    yielded_img = True
                except Exception:
                    yielded_img = False
            if not yielded_img:
                yield Static(self._chip_text(), classes="att-fallback")
            with Horizontal(classes="att-foot"):
                yield Static(Text(self._idx_text()), classes="att-idx")
                yield AttachmentDelete(self, "× 删除", classes="att-del")

        def _idx_text(self):
            sel = (getattr(self._app_ref, "_att_sel", -1) == self._index)
            return ("▍" if sel else " ") + str(self._index + 1)

        def _chip_text(self):
            att = self._att or {}
            w = int(att.get("w") or 0)
            h = int(att.get("h") or 0)
            line1 = "[图%d]" % (self._index + 1)
            if w > 0 and h > 0:
                line2 = "%d×%d" % (w, h)
            else:
                name = str(att.get("name") or "?")
                try:
                    from wchat_py.render import ellipsis as _ell
                    line2 = _ell(name, 8)
                except Exception:
                    line2 = name[:8]
            return Text(line1 + "\n" + line2)

        def set_selected(self, flag):
            try:
                self.set_class(bool(flag), "selected")
            except Exception:
                pass
            try:
                self.query_one(".att-idx", Static).update(Text(self._idx_text()))
            except Exception:
                pass

        def action_open_preview(self):
            try:
                self._app_ref._open_image_preview(self._index)
            except Exception:
                pass

        def action_remove(self):
            try:
                self._app_ref._remove_attachment(self._index)
            except Exception:
                pass

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self._app_ref._select_attachment(self._index)
            except Exception:
                pass
            try:
                self.focus()
            except Exception:
                pass
            try:
                if int(getattr(event, "chain", 1) or 1) >= 2:
                    self._app_ref._open_image_preview(self._index)
            except Exception:
                pass

    class ImageModal(ModalScreen):
        """双击缩略图打开的大图预览:默认 Fit 到可用格数,复用 AutoImage 跨协议显示;
        解码失败/终端不支持时给出明确说明;Esc / 右上角 ✕ 关闭。"""
        BINDINGS = [("escape", "cancel", "关闭")]

        def __init__(self, att):
            super().__init__()
            self._att = dict(att or {})

        def compose(self):
            att = self._att
            name = str(att.get("name") or os.path.basename(str(att.get("path") or "")) or "图片")
            w = int(att.get("w") or 0)
            h = int(att.get("h") or 0)
            meta = name + (("  ·  %d×%d" % (w, h)) if w > 0 and h > 0 else "")
            with Container(classes="dialog imgdialog"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title("图片预览"), classes="title")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                yield Label(Text(meta), classes="imgmeta")
                with VerticalScroll(id="imgbody"):
                    yield Static(Text("（正在加载图片…）", style=_pal["faint"]), id="imgph")
                yield Label(Text("Esc 关闭"), classes="dlgfoot")

        def on_mount(self):
            try:
                self.call_after_refresh(self._show_image)
            except Exception:
                self._show_image()

        def _show_image(self):
            try:
                body = self.query_one("#imgbody", VerticalScroll)
            except Exception:
                return
            try:
                body.remove_children()
            except Exception:
                pass
            path = str(self._att.get("path") or "")
            try:
                from PIL import Image as _PILImage
                _configure_textual_image_probe()
                im = _PILImage.open(path)
                im.load()
                aw = max(8, int(body.size.width) - 2)
                ah = max(4, int(body.size.height) - 2)
                try:
                    wc, hc = self.app._fit_image_cells(im, aw, ah)
                except Exception:
                    wc, hc = max(1, min(aw, im.width // 10)), max(1, min(ah, im.height // 20))
                img = _make_textual_image(im)
                img.styles.width = wc
                img.styles.height = hc
                try:
                    aw_now = int(body.size.width)
                    img.styles.margin = (1, 0, 0, max(0, (aw_now - wc) // 2))
                except Exception:
                    img.styles.margin = (1, 0, 0, 0)
                img.add_class("pvimg")
                body.mount(img)
            except Exception as e:
                try:
                    body.mount(Static(Text(
                        "无法预览此图片（文件损坏或当前终端不支持图片显示）\n%s" % str(e)[:120],
                        style=_pal["muted"]), classes="imgfail"))
                except Exception:
                    pass

        def action_cancel(self):
            self.dismiss(None)

    class UserImageTile(Vertical):
        """已发送用户消息里的只读图片缩略图(9×3 + 图N/双击提示):
        单击聚焦,双击或 Enter/o 用 ImageModal 看大图;文件已清理时降级显示失效 chip。"""
        can_focus = True
        BINDINGS = [
            ("enter", "open_preview", "查看"),
            ("o", "open_preview", "查看"),
        ]

        def __init__(self, app, index, att, **kw):
            super().__init__(**kw)
            self._app_ref = app
            self._index = index
            self._att = att

        def compose(self):
            att = self._att or {}
            thumb = att.get("thumb")
            yielded_img = False
            if thumb is not None:
                try:
                    yield _make_textual_image(thumb, classes="att-thumb")
                    yielded_img = True
                except Exception:
                    yielded_img = False
            if not yielded_img:
                yield Static(self._chip_text(), classes="att-fallback")
            with Horizontal(classes="att-foot"):
                yield Static(Text("图%d" % (self._index + 1)), classes="att-idx")
                yield Static(Text("双击"), classes="user-att-hint")

        def _chip_text(self):
            att = self._att or {}
            w = int(att.get("w") or 0)
            h = int(att.get("h") or 0)
            line1 = "[图%d]" % (self._index + 1)
            if w > 0 and h > 0:
                line2 = "%d×%d" % (w, h)
            else:
                line2 = "已失效"
            return Text(line1 + "\n" + line2)

        def action_open_preview(self):
            try:
                self._app_ref._open_image_att(self._att)
            except Exception:
                pass

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.focus()
            except Exception:
                pass
            try:
                if int(getattr(event, "chain", 1) or 1) >= 2:
                    self._app_ref._open_image_att(self._att)
            except Exception:
                pass

    class UserImageMessage(Vertical):
        """用户消息块:正文 Rich Text + 只读图片缩略图行(双击/Enter 可看大图)。
        单独给 .content 属性,兼容现有 _content_text / 选中复制等按 Static.content 读文本的路径。"""
        def __init__(self, text, atts, app, **kw):
            super().__init__(**kw)
            self._text = text
            self._atts = list(atts or [])
            self._app_ref = app

        @property
        def content(self):
            return self._text

        def compose(self):
            yield Static(self._text, classes="userecho-text")
            if self._atts:
                with HorizontalScroll(classes="userecho-thumbs"):
                    for i, att in enumerate(self._atts):
                        yield UserImageTile(self._app_ref, i, att,
                                            classes="user-att-tile")

    class ModalAction(Static):
        """弹窗里的全宽动作行(替代并排小方框按钮):左侧 ▸ 动作,右侧快捷键,
        鼠标悬停整行变紫;点击直接 dismiss(action)。"""
        def __init__(self, label, action, key="", width=54, **kw):
            self._action = action
            try:
                from wchat_py.render import display_width as _dw
            except Exception:
                _dw = lambda t: len(str(t or ""))
            left = "▸  " + str(label)
            key = str(key or "")
            pad = max(2, int(width) - _dw(left) - _dw(key))
            super().__init__(Text(left + " " * pad + key), **kw)

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.screen.dismiss(self._action)
            except Exception:
                try:
                    self.screen.action_cancel()
                except Exception:
                    pass

    def _confirm_button_labels(title, question=""):
        """权限类弹窗按钮用动作词(允许/拒绝/授权),普通确认保留 是/否。"""
        t = str(title or "")
        q = str(question or "")
        if any(k in t for k in ("工作目录外", "高危路径", "高危命令", "需要人工确认")):
            return "允许 (y/Enter)", "拒绝 (n/Esc)"
        if "授权" in t or "首次使用 MCP" in t or "授权" in q:
            return "授权 (y/Enter)", "拒绝 (n/Esc)"
        return "是 (y/Enter)", "否 (n/Esc)"

    class ConfirmModal(ModalScreen):
        """小弹窗(类 window/mac 的小确认框):标题 + 目标信息 + 问题 + 是/否。"""
        BINDINGS = [("y", "yes", "是"), ("n", "no", "否"),
                    ("escape", "no", "否"), ("enter", "yes", "是")]

        def __init__(self, title, mark, question):
            super().__init__()
            self._title = title
            self._mark = mark
            self._question = question

        def compose(self):
            # 三段式(用户给的样式参考):①标题(大字)→ ②`命中: xxx` 一行(单独、带标签、
            # 可换行,不截断;用户原话"弹窗里没有任何命中的文案,根本不知道为啥要授权")→
            # ③底部一行:左侧提问「是否执行?」、右侧「是 (y/Enter)」「否 (n/Esc)」两个按钮。
            with Container(classes="dialog"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title(self._title), classes="title")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                if self._mark:
                    try:
                        from wchat_py.render import mark_label_for as _mark_label_for
                        _mlabel = _mark_label_for(self._title, self._mark)
                    except Exception:
                        _mlabel = "详情"
                    with Vertical(classes="markbox"):
                        yield Label(Text(_mlabel), classes="marklabel")
                        yield Label(Text(self._mark), classes="markvalue")
                with Horizontal(classes="row"):
                    _q = self._question or ""
                    _q = _q if _q.endswith(("?", "？")) else (_q + "?")
                    yield Label(Text(_q), classes="ask")
                    _yes_lbl, _no_lbl = _confirm_button_labels(self._title, _q)
                    with Horizontal(classes="btns"):
                        yield Button(_yes_lbl, variant="success", id="yes")
                        yield Button(_no_lbl, variant="error", id="no")

        def on_button_pressed(self, event):
            self.dismiss(event.button.id == "yes")

        def action_yes(self):
            self.dismiss(True)

        def action_no(self):
            self.dismiss(False)

        def action_cancel(self):
            # × 等价 Esc;Esc 在确认框里的语义是"否"。
            self.dismiss(False)

    class InputModal(ModalScreen):
        """单行文本输入弹窗(如开启 auto 的 AUTO 签字)。dismiss(输入的字符串);
        Esc 取消 → dismiss(None)。区分"回车提交空串"与"取消":前者是""(用户确认空),
        后者是 None(用户按 Esc 放弃),由调用方决定语义(如 -l 取消不应默认选第 1 条)。"""
        BINDINGS = [("escape", "cancel", "取消")]

        def __init__(self, question):
            super().__init__()
            self._question = question

        def compose(self):
            with Container(classes="dialog"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title(self._question[:120]), classes="title")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                yield Input(id="imput", placeholder="输入内容…")
                yield Label(Text("Enter 确认 · Esc 取消"), classes="dlgfoot")

        def on_mount(self):
            try:
                self.query_one("#imput", Input).focus()
            except Exception:
                pass

        def on_input_submitted(self, event):
            self.dismiss(event.value)

        def action_cancel(self):
            self.dismiss(None)          # None = 取消(区别于回车提交的空串)

    class _HistList(Static):
        """历史候选列表(选中行紫 ▍ 高亮;点击行文本加载,点击行尾 × 删除;
        hover 行变蓝、× 才变红)。"""
        def __init__(self, owner=None, *args, **kwargs):
            super().__init__("", *args, **kwargs)
            self._owner = owner

        def on_click(self, event):
            try:
                y = int(getattr(event, "y", -1))
                x = int(getattr(event, "x", -1))
            except Exception:
                return
            try:
                if self._owner is not None and self._owner._click_row(y, x):
                    event.stop()
            except Exception:
                pass

        def on_mouse_move(self, event):
            try:
                y = int(getattr(event, "y", -1))
            except Exception:
                return
            try:
                if self._owner is not None:
                    self._owner._set_hover_row(y)
            except Exception:
                pass

        def on_leave(self, event):
            try:
                if self._owner is not None:
                    self._owner._set_hover_row(-1)
            except Exception:
                pass

    class _HistPageBar(Static):
        """历史分页条:可点击 ‹ 上一页 / 下一页 ›,中间只显示一次「第 x / y 页」。"""
        def __init__(self, owner=None, *args, **kwargs):
            super().__init__("", *args, **kwargs)
            self._owner = owner

        def on_click(self, event):
            try:
                x = int(getattr(event, "x", -1))
                y = int(getattr(event, "y", -1))
            except Exception:
                return
            try:
                if self._owner is not None and self._owner._page_click(x, y):
                    event.stop()
            except Exception:
                pass

    class HistoryPickModal(ModalScreen):
        """从列表里选一条历史(每页 10 条):↑↓ 选中、←→(或 l/n)翻页、
        Enter 加载、Del 或点击行尾 × 移到 .trash;点击行文本也能加载。
        dismiss 选中项的 1 基编号字符串(与旧输入框协议一致);Esc 返回 None(取消)。"""
        BINDINGS = [
            ("escape", "cancel", "取消"),
            ("up", "sel_prev", "上一条"),
            ("down", "sel_next", "下一条"),
            ("k", "sel_prev", "上一条"),
            ("j", "sel_next", "下一条"),
            ("left", "page_prev", "上一页"),
            ("right", "page_next", "下一页"),
            ("l", "page_prev", "上一页"),
            ("n", "page_next", "下一页"),
            ("pageup", "page_prev", "上一页"),
            ("pagedown", "page_next", "下一页"),
            ("enter", "load", "加载"),
            ("delete", "delete_sel", "删除"),
            # macOS 键盘上的 delete 实际发送 Backspace(⌫),必须一并接管
            ("backspace", "delete_sel", "删除"),
        ]
        PER = 10
        DEL_W = 7          # 行尾删除按钮区宽度:「 × 删除」(宽松的鼠标命中区)

        def __init__(self, question, choices):
            super().__init__()
            self._question = question
            self._choices = [str(c) for c in (choices or [])]
            self._page = 0
            self._sel = 0 if self._choices else -1
            self._row_meta = []      # [(全局下标, × 的列), ...]
            self._notice = ""
            self._hover_row = -1
            self._prev_span = None
            self._next_span = None

        @property
        def _pages(self):
            n = len(self._choices)
            return max(1, (n + self.PER - 1) // self.PER)

        def compose(self):
            with Container(classes="dialog history"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title("加载历史"), classes="title")
                    yield Label(Text("共 %d 条" % len(self._choices)),
                                classes="histcount")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                yield _HistList(self, id="hist_list")
                yield _HistPageBar(self, id="hist_page")
                yield Label(Text("↑↓ 选择 · ←→ 翻页 · Enter 加载 · ⌫/Del 删除 · Esc 取消"),
                            classes="dlgfoot")

        def on_mount(self):
            self._render_page()
            # 首帧布局前 content_size 还是 0;布局完成后再按真实宽度重排一次(右对齐 ×)
            try:
                self.call_after_refresh(self._render_page)
            except Exception:
                pass

        def _sel_row(self):
            """当前选中项在本页内的行号;不在本页返回 -1。"""
            start = self._page * self.PER
            if start <= self._sel < min(start + self.PER, len(self._choices)):
                return self._sel - start
            return -1

        def page_by(self, delta):
            np = self._page + delta
            if 0 <= np < self._pages:
                self._page = np
                # 翻页后选中新页首项(可见的高亮,避免“看不见当前选中项”)
                start = np * self.PER
                self._sel = start if start < len(self._choices) else -1
                self._hover_row = -1
                self._render_page()

        def action_page_prev(self):
            self.page_by(-1)

        def action_page_next(self):
            self.page_by(1)

        def _move_sel(self, delta):
            if not self._choices:
                return
            n = len(self._choices)
            cur = self._sel if 0 <= self._sel < n else 0
            new = max(0, min(n - 1, cur + delta))
            self._sel = new
            want_page = new // self.PER
            if want_page != self._page:
                self._page = want_page
                self._hover_row = -1
            self._render_page()

        def action_sel_prev(self):
            self._move_sel(-1)

        def action_sel_next(self):
            self._move_sel(1)

        def action_load(self):
            if 0 <= self._sel < len(self._choices):
                self.dismiss(str(self._sel + 1))

        def action_delete_sel(self):
            if 0 <= self._sel < len(self._choices):
                self._delete_index(self._sel)

        def _set_hover_row(self, y):
            try:
                n = len(self._row_meta)
            except Exception:
                n = 0
            yy = y if (0 <= y < n) else -1
            if yy == self._hover_row:
                return
            self._hover_row = yy
            self._render_page()

        def _page_click(self, x, y=0):
            if y != 0:
                return False
            if self._prev_span and self._prev_span[0] <= x <= self._prev_span[1]:
                if self._page > 0:
                    self.page_by(-1)
                    return True
            if self._next_span and self._next_span[0] <= x <= self._next_span[1]:
                if self._page < self._pages - 1:
                    self.page_by(1)
                    return True
            return False

        def _list_width(self):
            """列表绘制宽度:已布局时取真实宽度;首帧布局前按弹窗 CSS 推导。"""
            try:
                w = int(self.query_one("#hist_list", Static).content_size.width or 0)
                if w > 0:
                    return w
            except Exception:
                pass
            # HistoryPickModal .dialog width:78 - border(2) - padding左右(4) = 72
            return 72

        def _render_page(self):
            try:
                from wchat_py.render import display_width as _dw, ellipsis as _ell
            except Exception:
                _dw = lambda t: len(str(t or ""))
                _ell = lambda t, n: str(t or "")[:max(0, int(n))]
            W = max(4, self._list_width())
            start = self._page * self.PER
            end = min(start + self.PER, len(self._choices))
            out = Text()
            meta = []
            sel_local = self._sel_row()
            for i in range(start, end):
                local = i - start
                name = self._choices[i].replace("\n", " ").replace("\r", " ").replace("\t", " ")
                is_sel = (local == sel_local)
                is_hover = (local == self._hover_row)
                marker = "▍ " if is_sel else "  "
                prefix = marker + "%d. %s" % (i + 1, name[:80])   # 1 基(与 list_history 解析一致)
                # 右侧固定留出 DEL_W 列的「× 删除」按钮区:长文件名只截断名称部分,
                # 同时给鼠标一个足够宽的点击目标(不再只有 1 个字符的 ×)
                max_prefix = max(2, W - self.DEL_W)
                if _dw(prefix) > max_prefix:
                    head = marker + "%d. " % (i + 1)
                    room = max(1, max_prefix - _dw(head))
                    prefix = head + _ell(name[:80], room)
                if meta:
                    out.append("\n")
                num_style = (_pal["accent_hover"] if is_sel
                             else (_pal["hist_num_hover"] if is_hover else _pal["hist_num"]))
                name_style = (_pal["accent"] if is_sel
                              else (_pal["info"] if is_hover else _pal["hist_name"]))
                if is_sel:
                    name_style = "bold %s" % name_style
                _sp = prefix.find(". ")
                if _sp >= 0:
                    out.append(prefix[:_sp + 2], style=num_style)
                    _rest = prefix[_sp + 2:]
                    if _rest:
                        out.append(_rest, style=name_style)
                else:
                    out.append(prefix, style=name_style)
                pad = max(0, W - self.DEL_W - _dw(prefix))
                if pad:
                    out.append(" " * pad)
                xdel = max(0, W - self.DEL_W)
                # 删除按钮只在 hover 行(或未 hover 时的选中行)出现,避免整列噪音;
                # 宽度包含图标+文字,整块 DEL_W 列都可点击,鼠标不用精确瞄准单字符
                show_x = is_hover if self._hover_row >= 0 else is_sel
                if show_x:
                    lbl = " × 删除"
                    _lw = _dw(lbl)
                    if _lw < self.DEL_W:
                        lbl = " " * (self.DEL_W - _lw) + lbl
                    out.append(lbl, style=(_pal["red"] if is_hover else _pal["hist_del"]))
                else:
                    out.append(" " * self.DEL_W)
                meta.append((i, xdel))
            self._row_meta = meta
            try:
                self.query_one("#hist_list", Static).update(out if meta else Text("（无历史）"))
                # 分页条:左侧上一页、中间页码(只出现一次)、右侧下一页
                page_no = "第 %d / %d 页" % (self._page + 1, self._pages)
                left, right = "‹ 上一页", "下一页 ›"
                lw, mw, rw = _dw(left), _dw(page_no), _dw(right)
                mid_x = max(lw + 1, (W - mw) // 2)
                max_mid = W - rw - 1 - mw
                if max_mid > lw + 1:
                    mid_x = min(mid_x, max_mid)
                bar = Text()
                can_prev = self._page > 0
                can_next = self._page < self._pages - 1
                bar.append(left, style=_pal["pager"] if can_prev else _pal["pager_disabled"])
                bar.append(" " * max(1, mid_x - lw))
                bar.append(page_no, style=_pal["pager_mid"])
                bar.append(" " * max(1, W - (mid_x + mw) - rw))
                bar.append(right, style=_pal["pager"] if can_next else _pal["pager_disabled"])
                self._prev_span = (0, lw) if can_prev else None
                self._next_span = (W - rw, W - 1) if can_next else None
                if self._notice:
                    bar.append("\n")
                    bar.append(self._notice,
                               style=(_pal["yellow"] if str(self._notice).startswith("⚠")
                                      else _pal["muted"]))
                self.query_one("#hist_page", Static).update(bar)
            except Exception:
                pass

        def _delete_index(self, idx):
            if not (0 <= idx < len(self._choices)):
                return
            try:
                from wchat_py import session as _sessmod
                d = os.environ.get("WCHAT_HISTORY_DIR", "")
                name = self._choices[idx]
                ok, detail = _sessmod.trash_history(d, name)
            except Exception as e:
                ok, detail = False, str(e)
            if not ok:
                self._notice = "⚠ %s" % detail
                self._render_page()
                return
            try:
                self._choices.pop(idx)
            except Exception:
                pass
            n = len(self._choices)
            if n == 0:
                self._page = 0
                self._sel = -1
            else:
                if idx < self._sel:
                    self._sel -= 1
                elif self._sel >= n:
                    self._sel = n - 1
                if self._sel < 0:
                    self._sel = 0
                self._page = max(0, min(self._sel // self.PER, self._pages - 1))
            self._hover_row = -1
            self._notice = "已移到 .trash: %s" % name
            self._render_page()

        def _click_row(self, y, x):
            if not (0 <= y < len(self._row_meta)):
                return False
            idx, xdel = self._row_meta[y]
            if x >= xdel:
                self._delete_index(idx)
                return True
            # 点击行文本 = 选中并加载该行
            self._sel = idx
            self._hover_row = -1
            self.dismiss(str(idx + 1))
            return True

        def action_cancel(self):
            self.dismiss(None)          # None = 取消(区别于回车加载选中项)

    class WorkdirMenuModal(ModalScreen):
        """输入框上边框工作目录标题的弹出菜单:在文件管理器打开 / 更换工作目录。
        dismiss(action):"filemgr" / "change" / None(Esc 关闭)。"""
        BINDINGS = [("escape", "cancel", "关闭"),
                    ("o", "filemgr", "文件管理器打开"),
                    ("d", "change", "更换目录")]

        def __init__(self, full, compact):
            super().__init__()
            self._full = full
            self._compact = compact

        def compose(self):
            with Container(classes="dialog"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title("工作目录"), classes="title")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                yield Label(Text(self._compact), classes="path")
                _br = getattr(self.app, "_git_branch", "") or ""
                if _br:
                    yield Label(Text("git:" + _br), classes="pathmeta")
                yield _dialog_divider()
                with Vertical(classes="actions"):
                    yield ModalAction("在文件管理器打开", "filemgr", "o", id="filemgr")
                    yield ModalAction("更换工作目录…", "change", "d", id="change")
                yield Label(Text("点击或按 o / d 执行 · Esc 关闭"), classes="dlgfoot")

        def action_filemgr(self):
            self.dismiss("filemgr")

        def action_change(self):
            self.dismiss("change")

        def action_cancel(self):
            self.dismiss(None)

    class _BgHead(Static):
        """后台栏头行(框外):点它展开/收起。"""
        def __init__(self, owner, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._owner = owner

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            self._owner._toggle_expanded()

    class _BgBody(Static):
        """后台栏展开明细(圆角框内):行尾 × 停止对应进程。"""
        def __init__(self, owner, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._owner = owner

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                sx = int(getattr(event, "screen_x", getattr(event, "x", -1)))
                sy = int(getattr(event, "screen_y", getattr(event, "y", -1)))
                x = sx - int(self.region.x)
                y = sy - int(self.region.y)
            except Exception:
                return
            self._owner._click_body(y, x)

    class BackgroundBar(Vertical):
        """本会话后台进程栏(默认隐藏):收起一行无框,展开才给明细套圆角框。

        只认 `bgproc.snapshot()` 里的本会话登记项;无进程时整条 display:none
        不占布局高度。布局:
          · 收起:`▸ N 个 Shell` 单行(无框);
          · 展开:`▾ N 个 Shell` 头行留在框外,下面 `#bgbody` 为圆角框
            (宽上限 96 列,与内容 stream box 同一视觉语法),每进程一行命令/PID/×;
            超过 `MAX_ROWS` 行时只显示前几行 + "还有 N 个",不把输入框顶出屏幕。
          · 点头行:展开/收起;点进程行行尾 ×:立即停止该进程组;
            点框内普通空白不误收起/不误停。无进程时自动重置为折叠态。
        """

        MAX_COLS = 96
        MAX_ROWS = 6

        def __init__(self, content="", *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._rows = []          # 展开态进程行:[(proc_id, x_of_close_button) | (None, None)]
            self._expanded = False
            self._n_procs = 0
            self._head_text = ""
            self._body_text = ""

        def compose(self):
            yield _BgHead(self, "", id="bghead")
            yield _BgBody(self, "", id="bgbody")

        def _inner_width(self, width):
            """框内可用列数:外框宽 min(屏宽-2, 96),扣左右边框2+内边距2。"""
            W = max(20, int(width or 80))
            box_w = max(20, min(W - 2, self.MAX_COLS))
            return max(10, box_w - 4)

        def _head_widget(self):
            try:
                return self.query_one("#bghead", Static)
            except Exception:
                return None

        def _body_widget(self):
            try:
                return self.query_one("#bgbody", Static)
            except Exception:
                return None

        def _toggle_expanded(self):
            if self._n_procs <= 0:
                return
            self._expanded = not self._expanded
            try:
                self.app._bg_refresh(force=True)
            except Exception:
                pass

        def _click_body(self, y, x):
            if not self._expanded or self._n_procs <= 0:
                return
            row = int(y) - 1                    # 顶部边框占一行
            if not (0 <= row < len(self._rows)):
                return
            ent = self._rows[row]
            if not ent or ent[0] is None:
                return
            proc_id, xclose = ent
            if not (xclose <= x <= xclose + 1):
                return
            try:
                from wchat_py import bgproc as _bgproc
                _bgproc.request_stop(proc_id)
            except Exception:
                pass
            try:
                self.app._bg_refresh(force=True)
            except Exception:
                pass

        def set_rows(self, procs, width=80):
            try:
                from wchat_py.render import ellipsis as _ell, display_width as _dw
            except Exception:
                _ell = lambda t, n=None: str(t or "")
                _dw = lambda t: len(str(t or ""))
            procs = list(procs or [])
            self._n_procs = len(procs)
            head = self._head_widget()
            body = self._body_widget()
            if not procs:
                self._expanded = False
                self._rows = []
                self._head_text = ""
                self._body_text = ""
                for w in (head, body):
                    try:
                        if w is not None:
                            w.update("")
                    except Exception:
                        pass
                try:
                    self.set_class(False, "expanded")
                except Exception:
                    pass
                return
            arrow = "▾" if self._expanded else "▸"
            hout = Text()
            hout.append(arrow, style=_pal["accent"])
            hout.append(" %d 个 Shell" % len(procs), style=_pal["faint"])
            self._head_text = hout.plain
            if head is not None:
                try:
                    head.update(hout)
                except Exception:
                    pass
            meta = []
            bout = Text()
            inner_w = self._inner_width(width)
            if self._expanded:
                shown = procs[:self.MAX_ROWS]
                for k, p in enumerate(shown):
                    if k:
                        bout.append("\n")
                    stopping = p.get("status") == "stopping"
                    suffix = "  · PID %d%s  " % (
                        int(p.get("pid") or 0),
                        " · 停止中" if stopping else "")
                    prefix = ">_ "
                    avail = max(6, inner_w - _dw(prefix) - _dw(suffix) - 1)
                    cmd = _ell(p.get("command") or "", avail)
                    before = prefix + cmd + suffix
                    # body widget 坐标:左边框1 + 左内边距1 = 2
                    xclose = 2 + _dw(before)
                    bout.append(before, style=_pal["faint"])
                    bout.append("×", style=_pal["accent"])
                    meta.append((p.get("id"), xclose))
                if len(procs) > self.MAX_ROWS:
                    bout.append("\n")
                    bout.append("  … 还有 %d 个" % (len(procs) - self.MAX_ROWS),
                                style=_pal["faint"])
                    meta.append((None, None))
            self._rows = meta
            self._body_text = bout.plain
            if body is not None:
                try:
                    body.update(bout)
                except Exception:
                    pass
            try:
                self.set_class(self._expanded, "expanded")
            except Exception:
                pass

    class InputFrame(Vertical):
        """输入区整体圆角框(方案 A):工作目录标题用 border_title 嵌在上边框
        (`╭─ path · git:branch ▾ ───╮`),不再额外占一行。

        边框属于本控件自身,点击顶边框(标题区,y==0)稳定命中本控件 → 弹工作目录菜单;
        子控件(＋ / ❯ / 输入框)的点击仍由各自处理,互不影响。"""

        def on_click(self, event):
            try:
                if getattr(event, "widget", None) is not self:
                    return
                # 只有最多顶部边框行可点开工作目录菜单(下面是输入行/子控件区域)
                if int(getattr(event, "y", -1)) != 0:
                    return
                event.stop()
                self.app._open_workdir_menu()
            except Exception:
                pass

        def on_mouse_move(self, event):
            """鼠标移到顶边框(标题所在行)时标题变紫,移开恢复默认灰。"""
            try:
                if getattr(event, "widget", None) is not self:
                    return
                self.styles.border_title_color = (
                    _pal["accent"] if int(getattr(event, "y", -1)) == 0 else None)
            except Exception:
                pass

        def on_leave(self, event):
            try:
                self.styles.border_title_color = None
            except Exception:
                pass

    class PlusButton(Static):
        """输入框最左侧的「+」工具栏按钮:点击弹原生**多选**文件框(与 Ctrl-F 同一套)。
        方便鼠标用户(不必记 Ctrl-F);选中多个文件/图片各插一行占位。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                inp = self.app.query_one("#input", ChatInput)
                inp.action_pick_file()
                inp.focus()
            except Exception:
                pass

    class FootVendorBar(Static):
        """底部状态行左侧「厂商: xxx ▾」:点击 → 弹厂商列表(config 里所有 @model 组)。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app._open_foot_vendor()
            except Exception:
                pass

    class FootModelBar(Static):
        """底部状态行右侧「model: xxx ▾」:点击 → 弹 flash/pro 模型菜单。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app._open_foot_model()
            except Exception:
                pass

    class FootThinkBar(Static):
        """底部状态行「think: on / think: off」:点击直接切换思考开关。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app._toggle_foot_think()
            except Exception:
                pass

    class FootEffortBar(Static):
        """底部状态行「effort: default ▾」:点击弹 default/low/medium/high/max 选择。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app._open_foot_effort()
            except Exception:
                pass

    class PickModal(ModalScreen):
        """通用单选弹窗:标题 + OptionList + 提示。选中 dismiss 该 option 的 id;Esc dismiss None。

        为什么做成通用件:换厂商与换模型是两处不同数据源(文件里的组 / 环境里的 flash·pro),
        但交互(列出 → 点一个 → 关闭)完全一致。两套各写一份必然漂移。
        items: [(key, 显示文本, 是否为当前项)] —— 当前项后面缀「← 当前」。

        **鼠标 hover 不移动高亮**(刻意):紫字 = ↑↓ 当前选中(回车生效),hover = "这行可点"
        (蓝色)。两者语义不同,让 hover 去改 highlighted 会与 ↑↓ 打架 —— 鼠标只是扫过、
        没点,选中项就被永久改掉了(实测残留)。hover 的视觉反馈交给 CSS 的
        `option-list--option-hover`(蓝字,离开后 Textual 的 _on_leave 自动清)。
        """
        BINDINGS = [("escape", "cancel", "取消")]

        def __init__(self, title, items):
            super().__init__()
            self._title = title
            self._items = list(items or [])

        def compose(self):
            rows = []
            for key, label, cur in self._items:
                rows.append(Option(label + ("  ← 当前" if cur else ""), id=str(key)))
            with Container(classes="dialog"):
                with Horizontal(classes="dlghead"):
                    yield Label(_dialog_title(self._title), classes="title")
                    yield CloseX("✕", classes="closex")
                yield _dialog_divider()
                yield OptionList(*rows, id="picklist")
                # 两条路都写清楚:鼠标点即选;键盘 ↑↓ 移动紫字后回车。避免"悬停在某行却
                # 回车切了另一行"的困惑(紫字才代表回车选中的那项)。
                yield Label(Text("点击即选中 · ↑↓ 选择后回车 · Esc 取消"), classes="hint")

        def on_mount(self):
            try:
                ol = self.query_one("#picklist", OptionList)
                # 当前项作为默认高亮(用户一眼看到"现在是什么",不用去别处找)
                cur_idx = next((i for i, (k, _l, c) in enumerate(self._items) if c), 0)
                if ol.option_count:
                    ol.highlighted = min(cur_idx, ol.option_count - 1)
                ol.focus()
            except Exception:
                pass

        def on_option_list_option_selected(self, event):
            event.stop()
            self.dismiss(getattr(event.option, "id", None))

        def action_cancel(self):
            self.dismiss(None)


    # ---- 三栏布局:目录树 / 文件预览 / 分隔线 ----
    # 设计要点(与 .scratch/proto_v5.py 一致,已在原型里逐条验证):
    #  · 分隔线是独立 1 格宽 SplitLine:线、拖拽热区、<-> 指针三者合一;
    #    拖动改「它左边那一栏」的宽度。
    #  · 目录默认收起:dirbar width:0 消失,由 DirRail 2 格窄条(三角垂直居中、整条可点)替代。
    #  · 文件预览:未选文件时 display:none 不占宽;选中后出现;× 或 Esc 关闭。
    #  · 相邻两栏之间恒有且仅有一条线(栏本身不画 border)。
    class SplitLine(Static):
        """1 格宽竖向分隔线(细字符 │,不是整格实心色块);拖动改变左边一栏的宽度。"""

        def __init__(self, left_id, *, min_w=8, max_w=80, right_min=0, max_frac=None, **kw):
            super().__init__("│", **kw)
            self.left_id = left_id
            self.min_w = min_w
            self.max_w = max_w
            self.max_frac = max_frac         # 若设置:max_w 取"屏宽 × 这个比例"(随窗口自适应)
            self.right_min = right_min   # 给「右边所有栏」预留的最小宽度,防止拖宽左邻把右邻压没
            self._drag = False
            self._x0 = 0
            self._w0 = 0

        def on_mouse_down(self, event):
            try:
                # 清掉 Screen 已建立的文本选择状态:Screen 先于 widget 收到 mouse_down 会初始化
                # _select_state(于是拖分隔线时内容被选中)。这里按下即清,阻止拖拽过程中扩展选区。
                try:
                    self.screen.clear_selection()
                except Exception:
                    pass
                t = self.app.query_one(f"#{self.left_id}")
                self._drag = True
                self._x0 = event.screen_x
                self._w0 = t.size.width
                self.capture_mouse()
                self._pin()
                event.stop()
            except Exception:
                self._drag = False

        def _pin(self):
            # 拖拽/捕获期间钉住 ew-resize:Screen.update_pointer_shape 依赖 mouse_over,
            # 被 capture_mouse 抓走后会回落 default(实测:按下指针弹回)。直接写 reactive 绕开。
            try:
                self.screen._pointer_shape = "ew-resize"
            except Exception:
                pass

        def on_mouse_move(self, event):
            if not self._drag:
                return
            try:
                # 拖拽过程中持续清选择状态:防 Screen 在 _selecting 残留时继续扩展选区(拖分隔线误选内容)。
                try:
                    self.screen.clear_selection()
                except Exception:
                    pass
                t = self.app.query_one(f"#{self.left_id}")
                # max_w 可能是"屏宽 × max_frac"的动态上限(随窗口变化),否则用固定 max_w。
                cap = self.max_w
                if self.max_frac is not None:
                    try:
                        cap = max(self.min_w, int(self.screen.size.width * self.max_frac))
                    except Exception:
                        pass
                new_w = max(self.min_w, min(cap, self._w0 + (event.screen_x - self._x0)))
                # 再按「不能把右边压没」钳一次:左边栏起点到右邻右边界的可用宽度里,右侧至少留 right_min。
                if self.right_min > 0:
                    try:
                        parent_w = self.parent.size.width
                        # 左边栏从 x=0 起(目录/预览都在最左连续排列),右邻占 parent_w - new_w - 分隔线
                        avail = parent_w - new_w
                        # 右侧还剩多少?粗略:内容区宽度 = parent_w - 已用左栏宽 - 分隔线等
                        # 用实际:内容区最小 = right_min,则 new_w 最大 = parent_w - right_min - 分隔占位
                        new_w = min(new_w, max(self.min_w, parent_w - self.right_min - 2))
                    except Exception:
                        pass
                t.styles.width = new_w
                # 用户手动拖过 split2(改预览宽)→ 记下,之后不再自动套 50% 默认宽
                try:
                    if self.left_id == "filepreview":
                        self.app._fp_user_resized = True
                except Exception:
                    pass
                self._pin()
                event.stop()
            except Exception:
                pass

        def on_mouse_up(self, event):
            if self._drag:
                self._drag = False
                try:
                    self.release_mouse()
                except Exception:
                    pass
                try:
                    event.stop()
                except Exception:
                    pass

    class DirToggle(Static):
        """展开态的目录标题按钮:点击收起目录。独立控件自己接点击最可靠。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app.action_toggle_dir()
            except Exception:
                pass

    class DirRail(Static):
        """收起态窄条:整条可点,点它展开目录。它占原分隔线位置。"""

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app.action_toggle_dir()
            except Exception:
                pass

    class PreviewAction(Static):
        """预览区底部的可点动作条(如图片/视频的「打开所在目录」)。自带 path。"""

        def __init__(self, label, path, *a, **kw):
            super().__init__(label, *a, **kw)
            self._target_path = path

        def on_click(self, event):
            try:
                event.stop()
            except Exception:
                pass
            try:
                self.app._open_preview_path_dir(self._target_path)
            except Exception:
                pass

    class _FastScroll(VerticalScroll):
        """滚动条拖拽不带动画的 VerticalScroll。

        为什么会卡:Textual 的滚动条拖拽在 _on_mouse_move 里每一步都 post 一个
        ScrollTo(animate=not app.supports_smooth_scrolling);该标志**默认 False**
        (多数终端不发 in-band resize 去开它)→ animate=True、duration=0.1s。拖拽时
        密集的 mouse_move 不断打断/重建这个 0.1s 动画 → 每帧重绘 → 拖起来一顿一顿。
        而滚轮走的是另一条路径(ScrollUp/Down),所以滚轮不卡、只有拖条卡。

        这里强制拖拽的 ScrollTo 用 animate=False:直接跳到目标位置,不启动画、不重绘风暴。
        只影响滚动条拖拽;滚轮/scroll_end 等不受影响(它们不走 ScrollTo 消息)。"""

        def _on_scroll_to(self, message):
            try:
                if self._allow_scroll:
                    self.scroll_to(message.x, message.y, animate=False)
                    message.stop()
            except Exception:
                pass

    def _git_mark(status):
        """git status 状态码 → (标记字符, rich 颜色)。空标记表示无需特别标注。
        颜色用固定柔和色(不依赖终端 ansi 映射),与预览 diff 的增删色一致。"""
        s = (status or "").strip()
        if s.startswith("??"):
            return "?", _pal["green"]
        # porcelain 前两位: 索引态 + 工作区态;取有意义的那个
        c = s[1] if len(s) > 1 else (s[0] if s else "")
        if c == "M" or s[:1] == "M":
            return "M", _pal["yellow"]
        if c == "A" or s[:1] == "A":
            return "A", _pal["green"]
        if c == "D" or s[:1] == "D":
            return "D", _pal["red"]
        if c in ("R", "C") or s[:1] in ("R", "C"):
            return "R", _pal["cyan"]
        return "", ""

    def _worse_status(a, b):
        """目录聚合:两个状态取"更严重"的(D>M>A/R>? 之类)。用于目录节点标色。"""
        order = {"D": 5, "M": 4, "A": 3, "R": 2, "?": 1}
        def rank(st):
            m, _ = _git_mark(st)
            return order.get(m, 0)
        if a is None:
            return b
        if b is None:
            return a
        return a if rank(a) >= rank(b) else b

    def _collect_git_changes(root):
        """跑 git status --porcelain 收集 {相对路径: 状态码}。非 git 仓库 / git 缺失 → {}。"""
        import subprocess as _sp
        try:
            out = _sp.run(["git", "-C", str(root), "status", "--porcelain"],
                          capture_output=True, text=True, timeout=5)
            if out.returncode != 0:
                return {}
        except Exception:
            return {}
        amap = {}
        for line in (out.stdout or "").splitlines():
            if len(line) < 4:
                continue
            status = line[:2]
            path = line[3:].strip()
            # 重命名 "old -> new":取新路径
            if "->" in path:
                path = path.split("->")[-1].strip()
            path = path.strip('"')
            if path:
                amap[path] = status
        return amap

    def _collect_git_branch(root):
        """当前工作根的 git 分支名;detached HEAD 用短 commit;非 git 仓库 → ""。

        用符号引用而非解析 .git/HEAD:兼容 worktree / submodule / 上层仓库;
        超时与异常都静默退化为空(不阻断启动/刷新,也不显示假分支)。
        """
        import subprocess as _sp
        try:
            r = _sp.run(["git", "-C", str(root), "symbolic-ref", "--short", "-q", "HEAD"],
                        capture_output=True, text=True, timeout=5)
            br = (r.stdout or "").strip()
            if r.returncode == 0 and br:
                return br
            r2 = _sp.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True, timeout=5)
            sha = (r2.stdout or "").strip()
            if r2.returncode == 0 and sha:
                return sha
        except Exception:
            pass
        return ""

    # ---- 图片/视频预览辅助 ----
    IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff", ".tif"}
    VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv"}

    def _file_kind(path):
        """按扩展名判断预览类型:'image' / 'video' / 'text'。"""
        ext = os.path.splitext(str(path))[1].lower()
        if ext in IMAGE_EXTS:
            return "image"
        if ext in VIDEO_EXTS:
            return "video"
        return "text"

    def _ffmpeg_available():
        import shutil as _sh
        return _sh.which("ffmpeg") is not None

    def _video_first_frame(path, outdir):
        """用 ffmpeg 抽视频首帧到 outdir,返回图片路径;失败返回 None。

        关键:用 Popen + 重定向到 DEVNULL(而不是 subprocess.run(capture_output=True))。
        后者会强制走 os.fork —— 在多线程 GUI 进程里 fork 要复制大页表,实测会卡 10~20s。
        Popen 不 capture 时走 posix_spawn(不复制页表),秒回。"""
        import subprocess as _sp
        try:
            os.makedirs(outdir, exist_ok=True)
            out = os.path.join(outdir, "video_frame_%s.png"
                               % (abs(hash(str(path))) % (10 ** 8)))
            # -ss 0 取首帧;-frames:v 1 只出一帧;输出全部丢弃
            p = _sp.Popen(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path),
                           "-frames:v", "1", out],
                          stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
            try:
                p.wait(timeout=20)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
                return None
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
            return None
        except Exception:
            return None

    def _git_diff(root, relpath, *, staged=False, max_lines=6000):
        """取单个文件的「全文 + 改动嵌入」视图。用 -U999999 让上下文覆盖整个文件:
        未改行作普通上下文、改动处 `-` 删 / `+` 增,**同一位置**呈现,而非只给 ±3 行片段。
        返回 (text, ok)。"""
        import subprocess as _sp
        try:
            args = ["git", "-C", str(root), "diff", "HEAD", "-U999999", "--", relpath]
            out = _sp.run(args, capture_output=True, text=True, timeout=10)
            if out.returncode != 0:
                return "", False
            txt = out.stdout or ""
            # 丢掉 diff 头(diff --git / index / --- / +++)——全文视图里它们是噪音
            kept = []
            for line in txt.splitlines():
                if line.startswith("diff --git") or line.startswith("index "):
                    continue
                if line.startswith("--- ") or line.startswith("+++ "):
                    continue
                kept.append(line)
            txt = "\n".join(kept)
            lines = txt.splitlines()
            if len(lines) > max_lines:
                txt = "\n".join(lines[:max_lines]) + f"\n... (已截断,共 {len(lines)} 行)"
            return txt, True
        except Exception:
            return "", False

    def _diff_to_text(diff_text, lang="text"):
        """把统一 diff 文本渲染成 rich Text,兼顾「语法高亮 + 改动强调 + 行号」:
        - 每行先剥掉 diff 前缀(1 个 + / - / 空格),对正文用语言 lexer 上 token 色;
        - 新增行整行套深绿背景、删除行整行套深红背景(前景仍保留语法色);
        - 行号列在最左:显示「新文件行号」;删除行不在新文件里故行号留空(与常见 diff 工具一致);
        - @@ 行柔和蓝、文件头/其它行原样。
        这样与静态预览(_CodeStatic + 自定义行号槽)一致,文件一有改动也仍能看行号(用户实报)。"""
        from rich.text import Text as _T
        import re as _re
        try:
            from pygments.lexers import get_lexer_by_name
            try:
                lexer = get_lexer_by_name(lang or "text")
            except Exception:
                lexer = get_lexer_by_name("text")
            have_pyg = True
        except Exception:
            lexer = None
            have_pyg = False

        # pygments token → rich 样式(与静态预览共用同一套低饱和色板)
        def _rich_style(ttype):
            return _code_token_style(ttype)

        def _hl_line(code):
            """对一行代码正文上语法色,返回 rich Text。"""
            out = _T()
            if not have_pyg or not code:
                out.append(code or "")
                return out
            try:
                for ttype, val in lexer.get_tokens(code):
                    # pygments 会给每行自动补末尾 \n(即使单行)。这里去掉,否则正文每行
                    # 结尾自带一个换行、外层再 append("\n") 会变成双换行(行间多空行)。
                    if val.endswith("\n"):
                        val = val[:-1]
                    if val:
                        out.append(val, style=_rich_style(ttype))
            except Exception:
                out.append(code)
            return out

        def _gutter(num):
            """行号槽:固定 4 位右对齐 + 空格(预览上限 6000 行,4 位足够)。"""
            return ("%4s " % (str(num) if num is not None else "")), _CODE_GUTTER_COLOR

        blocks = []          # 分块:[(Text, is_change)] —— 连续同类行归一块,便于渲染成独立 widget 精确定位
        cur = None           # 当前块 Text
        cur_change = False   # 当前块是否改动块
        new_no = 1           # 新文件行号(上下文/新增行)
        old_no = 1           # 旧文件行号(删除行/上下文行用,让删除行也有号、不"消失")

        def _flush():
            nonlocal cur
            if cur is not None:
                blocks.append((cur, cur_change))
                cur = None

        for raw in diff_text.splitlines():
            # 去掉 git diff 的噪音提示行
            if raw.startswith("\\ No newline"):
                continue
            if raw.startswith("@@"):
                _flush()
                # 解析新旧起始行号 @@ -a,b +c,d @@
                try:
                    _m = _re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
                    if _m:
                        old_no = int(_m.group(1))
                        new_no = int(_m.group(2))
                except Exception:
                    pass
                _blk = _T()
                _blk.append(raw + "\n", style=_pal["info"])
                blocks.append((_blk, False))   # hunk 头单独成块(非改动块)
                continue
            if raw.startswith("+"):
                if cur is None or not cur_change:
                    _flush()
                    cur = _T()
                    cur_change = True
                body = raw[1:]
                _g, _gc = _gutter(new_no)
                cur.append(_g, style=_gc)
                cur.append("+", style="bold " + _pal["green"])
                cur.append_text(_hl_line(body))
                cur.stylize("on " + _pal["diff_add_bg"])
                cur.append("\n")
                new_no += 1
                continue
            if raw.startswith("-"):
                if cur is None or not cur_change:
                    _flush()
                    cur = _T()
                    cur_change = True
                body = raw[1:]
                _g, _gc = _gutter(old_no)   # 删除行显示其在旧文件里的行号
                cur.append(_g, style=_gc)
                cur.append("-", style="bold " + _pal["red"])
                cur.append_text(_hl_line(body))
                cur.stylize("on " + _pal["diff_del_bg"])
                cur.append("\n")
                old_no += 1
                continue
            if raw.startswith(" "):
                if cur is None or cur_change:
                    _flush()
                    cur = _T()
                    cur_change = False
                _g, _gc = _gutter(new_no)
                cur.append(_g, style=_gc)
                cur.append_text(_hl_line(raw[1:]))
                cur.append("\n")
                new_no += 1
                old_no += 1
                continue
            # 其它(空行等)原样,归上下文块
            if cur is None or cur_change:
                _flush()
                cur = _T()
                cur_change = False
            cur.append(raw + "\n")
        _flush()
        return blocks

    class DirTree(FilteredDirectoryTree):
        """只读展示工作目录结构。过滤隐藏文件/常见噪声目录;逐层惰性加载(Textual 自带)。

        视觉:文件用次级灰、目录略亮加粗、缩进引导线极淡;选中行不再整行反白,
        改成「紫色 ▍侧标 + 紫色粗体名称」(与全站「选中=紫色」语义一致、黑白终端都稳)。
        若有 git 改动集合(git_map = {相对路径: 状态码}),在文件名前加状态标记着色:
        修改=M 黄、新增/未跟踪=A/? 绿、删除=D 红。git_map 由 App 启动时用 git status 收集。
        """

        SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv", ".scratch",
                "dist", ".mypy_cache", ".pytest_cache"}
        # 目录树不用 emoji 图标(彩色 emoji 太吵),改用轻量三角/留白,目录与文件对齐更安静
        ICON_NODE_EXPANDED = "▾ "
        ICON_NODE = "▸ "
        ICON_FILE = "  "

        def __init__(self, path, *, git_map=None, **kw):
            super().__init__(path, **kw)
            # 根目录名已显示在目录页签头第二行(#dirtitle);树里不再重复显示根节点,
            # 避免「shell-scripts」上下出现两次,也少一层缩进和左侧多余引导线。
            self.show_root = False
            self.git_map = git_map or {}
            self._rebuild_dir_map()

        def _rebuild_dir_map(self):
            """按 git_map 重算每个目录的聚合状态(其下任意文件有改动 → 目录也标色)。
            dir_map[目录相对路径] = 该目录下最严重的状态码。git_map key 用 '/' 分隔(取自 git 输出)。"""
            self.dir_map = {}
            for relpath, st in self.git_map.items():
                parts = relpath.replace("\\", "/").split("/")
                for i in range(1, len(parts)):
                    d = "/".join(parts[:i])
                    prev = self.dir_map.get(d)
                    self.dir_map[d] = _worse_status(prev, st)

        def filter_paths(self, paths):
            for p in paths:
                try:
                    name = p.name
                except Exception:
                    continue
                if name.startswith(".") or name in self.SKIP:
                    continue
                yield p

        def render_label(self, node, base_style, style):
            """给文件/目录加 git 状态标记并统一层次:
            - 选中行:紫色 ▍侧标 + 紫色粗体,不铺反白背景;
            - 目录:浅灰粗体;普通文件:更暗一档次级灰(#8f8f8f),不抢内容区焦点;
            - git 改动:文件名前加 M/A/?/D 标记并着柔和状态色。
            文件按自身 relpath 查 git_map;目录按其下任意改动聚合(dir_map)。"""
            from rich.text import Text as _T
            try:
                label = super().render_label(node, base_style, style)
            except Exception:
                label = _T(str(getattr(node, "label", "")))
            try:
                path = node.data.path if getattr(node, "data", None) is not None else None
                if path is None:
                    return label
                root = getattr(self.app, "_workdir_full", None) or str(self.path)
                rel = os.path.relpath(str(path), str(root)).replace(os.sep, "/")
                st = self.dir_map.get(rel) if node.allow_expand else self.git_map.get(rel)
                mark, color = _git_mark(st) if st else ("", "")
                cursor_node = getattr(self, "cursor_node", None)
                is_cursor = cursor_node is not None and node is cursor_node
                if is_cursor:
                    label.stylize("bold " + _pal["accent"])
                    if mark:
                        label = _T.assemble((mark + " ", "bold " + (color or _pal["accent"])), label)
                    return _T.assemble(("▍ ", "bold " + _pal["accent"]), label)
                if node.allow_expand:
                    label.stylize("bold " + _pal["dir_folder"])
                else:
                    label.stylize(_pal["dir_file"])
                if st:
                    base = color or _pal["text_value"]
                    label.stylize(base if not node.allow_expand else ("bold " + base))
                    if mark:
                        return _T.assemble((mark + " ", "bold " + base), label)
            except Exception:
                pass
            return label

    class WchatApp(App):
        CSS = """
        Screen { layout: vertical; padding: 0; }
        /* 三栏并置:目录 | 分隔 | 预览 | 分隔 | 内容。输入区仍在其下方(Screen 纵向)。 */
        #mainrow { height: 1fr; }
        /* 目录栏:展开 24 格;收起 width:0 彻底消失,由 #dirrail 窄条替代 */
        #dirbar { width: 24; }
        #dirbar.collapsed { width: 0; }
        #dirbar.collapsed #dirtitle { display: none; }
        #dirbar.collapsed #dirtree { display: none; }
        /* 目录页签头与预览页签头统一:2 行高、左内边距 1;默认弱灰,鼠标 hover 提亮,
           目录树获得焦点时变紫(活动 pane 提示)。 */
        #dirtitle { height: 2; width: 1fr; padding: 0 1; color: #9a9a9a; pointer: pointer; }
        #dirtitle:hover { color: #d0d0d0; }
        #dirbar.active #dirtitle { color: #bd93f9; }
        /* 收起态窄条:overlay 悬浮(不占布局空间),常驻最左 1 格、极淡的 ▸;
           鼠标移到它上面时浮出成 2 格 + 提亮(可点)。这样收起态几乎不占视觉、也不挤压内容。 */
        #dirrail { width: 1; height: 1fr; layer: overlay; offset: 0 0;
                   display: none; color: #5a5a5a;
                   content-align: center top; pointer: pointer; }
        #dirrail.shown { display: block; }
        /* hover:不要背景色块!任何实心背景(含 alpha)在真终端里都输出成固定色 ——
           黑终端上是看不见的深灰、白终端上是一大坨黑块(用户实报)。改用「透明底 + 左侧细竖线
           (border-left solid=│) + 亮紫 ▸」:只有前景色和一条细线,黑底白底都清晰且不突兀。
           hover 宽度 2 给 border(1 格)+ ▸ 留位。 */
        #dirrail:hover { width: 2; color: #bd93f9; background: transparent;
                         border-left: solid #bd93f9; text-style: bold; }
        /* 分隔线:1 格宽已是终端最小单位(无法更细),靠调暗贴近背景避免"粗"的观感;
           hover 提亮(兼作不支持 Kitty 指针协议时的降级提示)。 */
        .split { width: 1; height: 1fr; background: transparent; color: #5a5a5a;
                 content-align: center middle; pointer: ew-resize; }
        .split:hover { color: #8a8a8a; }
        .split.hidden { display: none; }
        /* 目录树本体:文件次级灰、目录略亮;引导线极淡;选中行不反白(紫色侧标+紫字,
           具体文字在 DirTree.render_label 里按节点着色,这里把组件默认白底/反白全部关掉)。 */
        #dirtree { height: 1fr; padding: 0 1; background: transparent;
                   scrollbar-size-vertical: 1; scrollbar-color: #4a4a4a;
                   scrollbar-color-hover: #666666;
                   scrollbar-color-active: #808080;
                   scrollbar-background: transparent;
                   scrollbar-background-hover: transparent;
                   scrollbar-background-active: transparent; }
        DirTree > .tree--guides { color: #303030; }
        DirTree > .tree--guides-hover { color: #4a4a4a; }
        DirTree > .tree--guides-selected { color: #3a3a3a; }
        DirTree > .tree--highlight-line { background: transparent; }
        DirTree > .tree--highlight { color: #61afef; background: transparent; }
        DirTree > .tree--cursor { background: transparent; color: #bd93f9;
                                  text-style: bold; }
        DirTree:focus > .tree--cursor { background: transparent; color: #bd93f9;
                                        text-style: bold; }
        DirTree > .directory-tree--file { color: #9a9a9a; }
        DirTree > .directory-tree--folder { color: #c8c8c8; text-style: bold; }
        DirTree > .directory-tree--extension { text-style: none; }
        /* 文件预览栏:未选文件时 display:none 不占宽。
           上限靠 SplitLine 的 max_w 控;同时给内容区 min-width 兜底,预览拖再宽也压不没内容区。 */
        #filepreview { width: 40; min-width: 20; display: none; }
        #filepreview.shown { display: block; }
        /* 预览页签头:两行高(文件名 / 目录·类型·行数),左侧内边距 1;
           关闭 ✕ 放大为粗体 5×2 点击区,默认亮灰、hover 变紫,与弹窗关闭语义统一。 */
        #fphead { height: 2; width: 100%; padding: 0 1; }
        #fptitle { width: 1fr; height: 2; color: #c0c0c0;
                   text-wrap: nowrap; text-overflow: ellipsis; }
        #filepreview.active #fptitle { color: #e6e6e6; }
        #fpclose { width: 5; height: 2; color: #b8b8b8; content-align: right top;
                   text-style: bold; pointer: pointer; }
        #fpclose:hover { color: #bd93f9; }
        /* 预览区搜索条(默认隐藏,Ctrl+S 呼出)。VSCode 式一行:搜 输入框 计数 ↑ ↓ ×。 */
        #fpsearch { height: 3; width: 100%; display: none; background: $surface;
                    border: round #4a4a4a; padding: 0 1; }
        #fpsearch.open { display: block; }
        #fpsearch_icon { width: 2; color: #6a6a6a; content-align: center middle; }
        #fpsearch_input { width: 1fr; height: 1; background: transparent; border: none;
                          padding: 0 1; }
        #fpsearch_input:focus { background: transparent; }
        #fpsearch_count { width: 8; color: #8a8a8a; content-align: center middle; }
        #fpsearch_prev, #fpsearch_next, #fpsearch_close {
            width: 3; color: #8a8a8a; content-align: center middle; pointer: pointer; }
        #fpsearch_prev:hover, #fpsearch_next:hover, #fpsearch_close:hover { color: #bd93f9; }
        /* 预览区底部动作条(图片/视频的「打开所在目录」):可点,hover 变紫 */
        .pvact { height: auto; padding: 0 1; margin-top: 1; color: #61afef;
                 pointer: pointer; }
        .pvact:hover { color: #bd93f9; text-style: underline; }
        /* 预览正文:左右留 1 格呼吸空间;行号/代码亮度由 _syntax_to_text 低饱和色板控。
           滚动条与另外两栏同色,聚焦预览时 thumb 变紫作为活动 pane 提示。 */
        #fpbody { height: 1fr; padding: 0 1; overflow-x: auto; overflow-y: auto;
                  scrollbar-size-vertical: 1; scrollbar-size-horizontal: 1;
                  scrollbar-color: #4a4a4a;
                  scrollbar-color-hover: #666666;
                  scrollbar-color-active: #808080;
                  scrollbar-background: transparent;
                  scrollbar-background-hover: transparent;
                  scrollbar-background-active: transparent; }
        /* 内容区兜底最小宽度:预览再怎么拖宽,也不让它被压没(免得对话读不了)。 */
        #contentbox { height: 1fr; border: none; padding: 0; margin: 0; min-width: 40; }
        /* 空态欢迎提示:首次进入(或清屏 -cl/-n 后)内容区为空时,在正中显示两行:
           ▍ 标题 + 副标题,逐行水平居中(对称而不是整块左对齐),两行间空一行。
           独立成一个 #welcome widget 挂在 #contentbox 里(**不进 #content 消息列表**),避免污染
           对话正文与"内容区无纯空白子件"那类判据;有逻辑块时它隐藏、让 #content 独占整块。
           颜色全走当前主题 _pal,黑白终端一致可读。 */
        #welcome { display: none; height: 1fr; width: 1fr;
                   content-align: center middle; text-align: center;
                   color: #8a8a8a; padding: 0 2; }
        /* 空态:藏起 #content、亮出 #welcome(由 _set_welcome 切 #contentbox 的 .empty 类) */
        #contentbox.empty #content { display: none; }
        #contentbox.empty #welcome { display: block; }
        #content { height: 1fr; padding: 1 2 0 2; margin: 0; border: none;
                   scrollbar-size-vertical: 1;
                   scrollbar-color: #4a4a4a;
                   scrollbar-color-hover: #666666;
                   scrollbar-color-active: #808080;
                   scrollbar-background: transparent;
                   scrollbar-background-hover: transparent;
                   scrollbar-background-active: transparent; }
        /* 宽屏下正文块限制阅读宽度,避免长文横跨整块 2K 屏;小块(回显/提示)不受影响。 */
        #content > * { max-width: 120; }
                 #content .reason { text-wrap: nowrap; text-overflow: ellipsis; }
         /* -tf=on 的思考是**忠实多行**:允许自然折行、不裁字(否则 nowrap+ellipsis 会把每行
            掐成一截,且补空格会互相顶——正是要修掉的观感)。两条同特异性,后者覆盖前者。 */
         #content .reason-full { text-wrap: wrap; text-overflow: clip; }
        /* 逻辑块之间空一行(用户要求:内容/输入回显/思考/工具块之间别太挤)。
           用 margin-top 而不是插空 Static:空 Static 会被"无纯空白子件"的闸门判红,
           且会污染消息列表。continuation(工具块的框线/状态行)不加 .blk。 */
        #content .blk { margin-top: 1; }
        /* 用户消息作为新一轮起点:除块间距外再多留一行,并让正文保持主文字亮度 */
        #content .userecho.blk { margin-top: 2; }
        /* 带图片的用户消息:正文 + 只读缩略图行(双击/Enter 看大图;主题色映射黑白都稳) */
        #content .imgecho { width: 100%; height: auto; max-width: 120; }
        #content .imgecho > .userecho-text { width: auto; height: auto; }
        #content .userecho-thumbs { width: 100%; height: auto; max-height: 5; margin-top: 1;
            overflow-x: auto; overflow-y: hidden; scrollbar-size-horizontal: 1;
            scrollbar-color: #4a4a4a; scrollbar-color-hover: #666666;
            scrollbar-color-active: #808080; scrollbar-background: transparent;
            scrollbar-background-hover: transparent;
            scrollbar-background-active: transparent; }
        .user-att-tile { pointer: pointer; }
        .user-att-tile .att-idx { width: 4; }
        .user-att-hint { width: 5; height: 1; color: #808080; content-align: left middle; }
        .user-att-tile:focus .att-idx,
        .user-att-tile:hover .att-idx, .user-att-tile:hover .user-att-hint,
        .user-att-tile:focus .user-att-hint { color: #bd93f9; }
        #content .hintgroup { width: 100%; max-width: 120; height: auto; }
        #content .hintgroup.multi { pointer: pointer; }
        /* -simplest 活动折叠块:头行【处理中/处理完成】在框外,只有展开的明细在 stream box 里。
           头行 always 无框;展开态明细框圆角灰框 + 内边距,内容最多 14 行(加边框总高 16),
           超出在明细区原生竖向滚动,滚动条用强调紫与内容区灰色整体滚动条区分。 */
        #content .activity { pointer: pointer; width: 100%; max-width: 96;
                            height: auto; max-height: 17; overflow: hidden;
                            padding: 0; border: none; background: transparent; }
        #content .activity.expanded { border: none; padding: 0; }
        #content .activity > .activity-head { height: 1; width: 1fr; padding: 0; pointer: pointer; }
        #content .activity > .activity-detail { display: none; height: auto; max-height: 16;
                            overflow-y: auto; overflow-x: hidden; padding: 0 1;
                            border: round #4a4a4a; background: transparent;
                            scrollbar-size-vertical: 1; scrollbar-color: #4a4a4a;
                            scrollbar-color-hover: #666666; scrollbar-color-active: #808080;
                            scrollbar-background: transparent;
                            scrollbar-background-hover: transparent;
                            scrollbar-background-active: transparent; }
        #content .activity.expanded > .activity-detail { display: block; }
        #content .activity .activity-body { height: auto; width: 1fr; padding: 0; }
        #status { height: 0; padding: 0; margin: 0; }
        /* 本会话后台进程栏:默认隐藏不占高度;收起态只有头行(无框);
           展开态头行留在框外,明细 #bgbody 套圆角灰框(max-width 96,与 stream box 同语法)。
           每行在 set_rows 中按框内宽度截断,禁止自动折行。 */
        #bgbar { height: auto; padding: 0 1; background: transparent;
                 display: none; }
        #bgbar.shown { display: block; }
        #bgbar > #bghead { height: 1; width: 100%; padding: 0; color: #6a6a6a;
                          pointer: pointer; text-wrap: nowrap; text-overflow: ellipsis; }
        #bgbar > #bgbody { display: none; height: auto; width: 100%; max-width: 96;
                           padding: 0 1; border: round #4a4a4a;
                           background: transparent; color: #6a6a6a;
                           text-wrap: nowrap; text-overflow: ellipsis; }
        #bgbar.expanded > #bgbody { display: block; }
        /* 与输入框 placeholder 同一灰 + 斜体(#6a6a6a italic),深色终端上也看得清。
           旧值是 #666666:auto 标记又被 \033[2m(dim) 压暗成 ~#494949,几乎看不见。 */
        #status.on { height: auto; max-height: 6; padding: 0 1; color: #6a6a6a; text-style: italic; }
        /* 输入区整体圆角框(方案 A):工作目录标题嵌在上边框(border_title),
           框内只留 ＋ / ❯ / 输入框一行。标题默认 #8a8a8a,鼠标移到上边框变紫
           (InputFrame.on_mouse_move);窄屏由 Textual 的 border title 自动截断省略。 */
        #inputline { height: auto; width: 100%; align-vertical: top; }
        /* 所有弹窗统一设计语言:更亮的卡片边框(#9a9a9a) + 1 2 内边距 + 紫色 ▍标题 +
           细内分隔线 + 底部快捷键提示;不用固定深色底(浅色终端会翻车),靠对比与结构分层。
           注:Textual 8.x 无 box-shadow,试过单边 outline 模拟投影会渲染成断开矩形,弃用。 */
        .dlghead { height: 2; width: 100%; align-vertical: top; }
        .dlghead > Label { width: 1fr; height: 1; margin-top: 0; }
        .closex { width: 5; height: 2; color: #b8b8b8; content-align: right top;
                  text-style: bold; pointer: pointer; }
        .closex:hover { color: #bd93f9; }
        .dlgdivider { height: 1; width: 100%; color: #4a4a4a; text-wrap: nowrap;
                      text-overflow: clip; overflow: hidden; }
        .dlgdesc { width: 1fr; color: #808080; margin-top: 0; margin-bottom: 0; }
        .dlgfoot { width: 1fr; color: #6a6a6a; margin-top: 1; }
        .modalaction { width: 100%; height: 1; color: #c8c8c8; pointer: pointer; }
        .modalaction:hover { color: #bd93f9; }
        WorkdirMenuModal { align: center middle; background: $background 80%; }
        WorkdirMenuModal .dialog { width: 60; height: auto; max-height: 18; border: round #9a9a9a;
                                   background: #262a31; padding: 1 2; }
        WorkdirMenuModal .title { width: 1fr; text-style: bold; color: $text; }
        WorkdirMenuModal .path { width: 1fr; color: #d0d0d0; text-style: bold; margin-top: 1; }
        WorkdirMenuModal .pathmeta { width: 1fr; color: #808080; }
        WorkdirMenuModal .actions { height: auto; width: 100%; margin-top: 1; }
        /* `/` 命令菜单:整宽带边框面板,贴在输入框正上方。默认 display:none,打 / 时加 .open。
           OptionList 本身不出边框(边框给外层 panel),背景透明与终端底融合。 */
        #slashpanel { height: auto; max-height: 14; border: round #6a6a6a; margin: 0 1;
                      padding: 0 1; background: transparent; display: none; }
        #slashpanel.open { display: block; }
        #slashlist { height: auto; max-height: 12; background: transparent; border: none;
                     padding: 0;
                     scrollbar-size-vertical: 1; scrollbar-color: #444444;
                     scrollbar-color-hover: #666666; scrollbar-color-active: #808080;
                     scrollbar-background: transparent;
                     scrollbar-background-hover: transparent;
                     scrollbar-background-active: transparent; }
        /* 选中项**只靠文字变紫**(像 claude code):整行文字都变紫,不要背景块、不要加粗。
           直接把 OptionList 自带高亮(背景+字色+bold)覆盖成:透明底 + 紫字 + 无 bold。 */
        #slashlist > .option-list--option-highlighted { background: transparent; color: #bd93f9; text-style: none; }
        #slashlist:focus > .option-list--option-highlighted { background: transparent; color: #bd93f9; text-style: none; }
        #slashlist > .option-list--option-hover { background: transparent; }
        #slash_title { height: auto; color: $text; text-style: bold; padding: 0; }
        #slash_hint { height: auto; color: #6a6a6a; text-style: italic; padding: 0; }
        /* 输入框是主操作区:比其余信息框稍亮一档(默认 #8a8a8a,聚焦 #a8a8a8),
           顶部内边距 1 行让工作目录标题所在上边框整体上移一格(输入行仍贴底),
           标题与输入行之间留出一行呼吸空间;max-height 开大 1 行保持多行输入高度。 */
        #inputrow { height: auto; max-height: 15; border: round #8a8a8a;
                    background: transparent; padding: 1 2 0 2;
                    border-title-color: #a8a8a8; border-title-align: left; }
        #inputrow:focus-within { border: round #a8a8a8; }
        /* 常驻提示符 ❯:独立 widget,输入/清空都在,placeholder 消失它也不走(像 claude code)。
           宽度 2 给字符后留一格;用品牌紫与用户消息前缀/选中态呼应,placeholder 保持弱灰。 */
        #prompt { width: 2; height: auto; color: #bd93f9; padding: 0; }
        /* 输入框最左侧「+」附件按钮(可点 → 多选文件/图片):单色几何字形与 ▍/❯/▸ 同一套
           设计语言(不用彩色 emoji),固定 3 格热区;颜色走浅/深主题映射,黑白终端都可见。 */
        #plusbtn { width: 3; height: auto; color: #c8c8c8; text-style: bold; padding: 0;
                   content-align: center middle; }
        #plusbtn:hover { color: #bd93f9; text-style: bold; }
        #input { width: 1fr; height: auto; max-height: 12; background: transparent;
                 border: none; padding: 0; }
        #input:focus { background: transparent; }
        /* 输入框图片附件缩略图栏(在文本输入行上方;无附件 display:none 不占高度):
           每张 9×3 格缩略图 + 底部编号/「× 删除」宽按钮;多张横向滚动。
           颜色全部走深浅主题映射,黑白终端一致可读。 */
        #attachbar { display: none; height: auto; max-height: 5; width: 100%;
                     padding: 0; margin: 0; background: transparent;
                     overflow-x: auto; overflow-y: hidden;
                     scrollbar-size-horizontal: 1; scrollbar-color: #4a4a4a;
                     scrollbar-color-hover: #666666; scrollbar-color-active: #808080;
                     scrollbar-background: transparent;
                     scrollbar-background-hover: transparent;
                     scrollbar-background-active: transparent; }
        #attachbar.shown { display: block; }
        .att-tile, .user-att-tile { width: 9; height: 4; padding: 0; margin: 0 1 0 0;
                    background: transparent; }
        .att-thumb { width: 9; height: 3; background: transparent; }
        .att-fallback { width: 9; height: 3; content-align: center middle;
                        text-align: center; color: #a8a8a8; background: transparent; }
        .att-foot { width: 9; height: 1; }
        .att-idx { width: 3; height: 1; color: #808080; }
        .att-tile.selected .att-idx { color: #bd93f9; text-style: bold; }
        .att-tile:focus .att-idx { color: #bd93f9; text-style: bold; }
        .att-del { width: 6; height: 1; color: #808080; pointer: pointer;
                   content-align: left middle; }
        .att-del:hover { color: #e06c75; }
        /* 底部状态行(贴窗口最底,恒常驻 —— 极简模式也不隐藏):
           左一组「厂商 · model · think · effort」可点(中间统一 · 分隔),右侧留白后是 token。
           标签压暗为 #6a6a6a、值提亮为 #a8a8a8(由 _foot_styled 的 span 分层),
           可点项 hover 时值变紫(标签保持弱灰);token 用次级灰 #8a8a8a。
           分隔符压到 #4a4a4a,只做弱分隔。 */
        #footbar { height: 1; padding: 0 0 0 1; background: transparent; color: #a8a8a8; }
        .footsep { width: 3; color: #4a4a4a; content-align: center middle; }
        #foot_vendor { width: auto; color: #a8a8a8; pointer: pointer; }
        #foot_vendor:hover { color: #bd93f9; }
        #foot_model { width: auto; color: #c8c8c8; pointer: pointer; }
        #foot_model:hover { color: #bd93f9; }
        #foot_think, #foot_effort { width: auto; color: #a8a8a8; padding: 0; pointer: pointer; }
        #foot_think:hover, #foot_effort:hover { color: #bd93f9; }
        #foot_token { width: auto; color: #8a8a8a; text-align: right; dock: right; padding: 0; }
        /* 通用单选弹窗(换厂商 / 换模型共用):统一弹窗外壳 + 列表 + 提示。 */
        PickModal { align: center middle; background: $background 80%; }
        PickModal .dialog { width: 64; height: auto; max-height: 22; border: round #9a9a9a;
                            background: #262a31; padding: 1 2; }
        PickModal .title { width: 1fr; text-style: bold; color: $text; }
        PickModal .hint { width: 1fr; color: #6a6a6a; margin-top: 1; }
        PickModal #picklist { height: auto; max-height: 14; background: transparent; border: none;
                              padding: 0; margin-top: 1;
                              scrollbar-size-vertical: 1; scrollbar-color: #444444;
                              scrollbar-color-hover: #666666; scrollbar-color-active: #808080;
                              scrollbar-background: transparent;
                              scrollbar-background-hover: transparent;
                              scrollbar-background-active: transparent; }
        /* 选中项只靠文字变紫(与 / 菜单同一套:不要背景块、不要加粗)。
           紫 = ↑↓ 当前选中(回车生效),**只有 ↑↓ 能动它**。 */
        PickModal #picklist > .option-list--option-highlighted { background: transparent; color: #bd93f9; text-style: none; }
        PickModal #picklist:focus > .option-list--option-highlighted { background: transparent; color: #bd93f9; text-style: none; }
        /* hover = "这行可以点",与"当前选中"是**两件事**,故用另一种颜色区分,且**绝不动 highlighted**。
           用蓝色(#61afef,.pvact 同款链接色,黑白终端都看得见);**不用下划线**(用户明确要求)。
           背景必须 transparent:实心背景在真终端会输出成固定 RGB,黑终端看不见、白终端一大块。 */
        PickModal #picklist > .option-list--option-hover { background: transparent; color: #61afef; text-style: none; }
        /* placeholder 与思考文本同档灰、斜体,用户好区分(默认 $text 40% 偏亮) */
        #input .text-area--placeholder { color: #6a6a6a; text-style: italic; }
        /* 选中文字高对比:默认 ansi-dark 用 ansi_bright_blue,部分终端配色下几乎看不见(用户实报
           "选中色十分暗,基本看不到")。改用不依赖终端 ansi 映射的固定蓝底白字,深色终端也清晰。
           输入框(text-area--selection)与内容区(Screen 选中)统一同一套。 */
        #input .text-area--selection { background: #3a6df0; color: #ffffff; }
        Screen > .screen--selection { background: #3a6df0; color: #ffffff; }
        ConfirmModal { align: center middle; background: $background 80%; }
        /* 三段式布局:标题 / 目标信息块 / 底行(提问 + 两个按钮)。 */
        ConfirmModal .dialog { width: 78; height: auto; max-height: 18; border: round #9a9a9a;
                               background: #262a31; padding: 1 2; }
        ConfirmModal .title { width: 1fr; text-style: bold; color: $text; }
        /* 目标信息:弱灰标签 + 主文字加粗值,左侧一条细竖线形成独立信息块 */
        ConfirmModal .markbox { width: 1fr; height: auto; margin-top: 1; padding-left: 1;
                                border-left: solid #4a4a4a; }
        ConfirmModal .marklabel { width: 1fr; height: 1; color: #808080; }
        ConfirmModal .markvalue { width: 1fr; height: auto; color: #e6e6e6;
                                  text-style: bold; }
        ConfirmModal .row { height: auto; margin-top: 1; }
        ConfirmModal .ask { width: 1fr; height: 3; content-align: left middle; color: $text; }
        ConfirmModal .btns { width: auto; height: auto; }
        ConfirmModal .btns Button { min-width: 14; margin: 0 0 0 1; background: transparent;
            color: #c8c8c8; border: round #6a6a6a; text-style: none; }
        ConfirmModal .btns Button .button--label { background: transparent; color: #c8c8c8; }
        ConfirmModal .btns Button:hover { background: transparent; color: #e6e6e6; border: round #c8c8c8; }
        ConfirmModal .btns Button:hover .button--label { background: transparent; color: #e6e6e6; }
        ConfirmModal .btns Button:focus { background: transparent; color: #ffffff; border: round #bd93f9; }
        ConfirmModal .btns Button:focus .button--label { background: transparent; color: #ffffff; }
        ConfirmModal .btns Button.-style-default,
        ConfirmModal .btns Button.-style-primary,
        ConfirmModal .btns Button.-style-warning,
        ConfirmModal .btns Button.-style-success,
        ConfirmModal .btns Button.-style-error {
            background: transparent; color: #c8c8c8; border: round #6a6a6a; }
        InputModal { align: center middle; background: $background 80%; }
        InputModal .dialog { width: 66; height: auto; max-height: 14; border: round #9a9a9a;
                             background: #262a31; padding: 1 2; }
        InputModal .title { width: 1fr; text-style: bold; color: $text; }
        InputModal #imput { height: 3; border: round #5a5a5a; background: transparent;
                            padding: 0 1; margin-top: 1; }
        InputModal #imput:focus { border: round #bd93f9; }
        InputModal #imput > .input--placeholder { color: #6a6a6a; text-style: italic; }
        HistoryPickModal { align: center middle; background: $background 80%; }
        HistoryPickModal .dialog { width: 78; height: auto; max-height: 24; border: round #9a9a9a;
                                   background: #262a31; padding: 1 2; }
        HistoryPickModal .title { width: 1fr; text-style: bold; color: $text; }
        HistoryPickModal .dlghead .histcount { width: auto; height: 1; margin-right: 2;
                                               color: #808080; content-align: right middle; }
        HistoryPickModal #hist_list { height: auto; max-height: 12; margin-top: 1; }
        HistoryPickModal #hist_page { height: auto; width: 100%; margin-top: 1; color: #a8a8a8;
                                      pointer: pointer; }
        HistoryPickModal .dlgfoot { margin-top: 1; }
        ImageModal { align: center middle; background: $background 80%; }
        ImageModal .dialog { width: 90%; height: 80%; max-width: 120; max-height: 40;
                             border: round #9a9a9a; background: #262a31; padding: 1 2; }
        ImageModal .title { width: 1fr; text-style: bold; color: $text; }
        ImageModal .imgmeta { width: 1fr; height: 1; color: #a8a8a8; }
        ImageModal #imgbody { width: 100%; height: 1fr; background: transparent; border: none;
                              padding: 0; scrollbar-size-vertical: 1;
                              scrollbar-color: #4a4a4a; scrollbar-color-hover: #666666;
                              scrollbar-color-active: #808080;
                              scrollbar-background: transparent; }
        ImageModal .dlgfoot { margin-top: 1; }
        """
        # 复制/退出:mac 常规 cmd+c=super+c 复制选中(内容区或输入框);ctrl+c 有选中则复制、
        # 无选中则按原逻辑(空闲退出/生成中打断)。**priority=True** 让 App 优先于 TextArea 的
        # ctrl+c/super+c,统一在一处判断"先复制选区",避免被输入框的 copy 吞掉(用户实报:
        # 内容区选中后 cmd+c 复制不了、只剩个别机器 ctrl-c 能用)。
        BINDINGS = [
            Binding("ctrl+c", "ctrl_c", "复制/打断", priority=True, show=False),
            Binding("super+c", "copy_selection", "复制", priority=True, show=False),
            # Ctrl+D 不再退出(唯一退出是 /q);保留按键只为在跑着时也能打断,且不显示在底栏。
            Binding("ctrl+d", "maybe_quit", "打断", show=False),
            # 改动块跳转(Mac 上没有可靠的 Alt 组合键,改用 ctrl+n/p)。
            # TextArea 不吞 ctrl+键,App 级绑定即可;priority=True 作保险。
            # 预览没开时 action 内部不消费,不影响正常使用;普通 n/p 打字不受影响。
            Binding("ctrl+n", "jump_change_next", "下一处改动", priority=True, show=False),
            Binding("ctrl+p", "jump_change_prev", "上一处改动", priority=True, show=False),
            # 预览区搜索(仅预览可见时消费):弹输入框,回车跳到第一个命中并高亮。
            Binding("ctrl+s", "search_preview", "搜索预览", priority=True, show=False),
        ]
        # 加载历史时最多原生渲染这么多条(其余折叠;见 _mount_history)。避免整份几百条塞进
        # 内容区导致布局/渲染爆掉(那是 TUI 下"切换提示有了、正文空白"的真因)。
        HIST_MAX = 60

        def __init__(self):
            super().__init__()
            # 主题用 ansi-dark / ansi-light:Screen 背景发 \e[49m(=终端默认背景),
            # 与终端背景彻底融合、消除"内容区 vs 终端"的色差细缝;具体 UI 颜色由
            # 当前深浅主题色板(CSS + Python rich 样式)统一提供。
            self.theme = "ansi-light" if _theme_mode == "light" else "ansi-dark"
            self._q = queue.Queue()
            self._reason = ""
            self._answer = ""
            self._live_widget = None
            self._last_marker = None
            self._busy = False
            self._bg_auto_notify_count = 0  # 本用户轮内后台任务完成自动续轮计数(防循环)
            self._has_blocks = False        # 内容区是否已有"逻辑块"(决定是否加块间空行)
            self._pending = queue.Queue()   # M4:运行期补充消息(线程安全);worker 每小轮 poll 注入
            # `/` 命令菜单状态。_slash_level=1 一级(命令列表)/2 二级(枚举选项);
            # _slash_items 是**当前展示**的列表(一级:catalog 条目;二级:选项元组);
            # _slash_second 在二级时记录 {"name":命令,"opts":[...]},供回退/拼接。
            self._slash_open = False
            self._slash_level = 1
            self._slash_items = []
            self._slash_second = None
            # 输入框上方的工作目录栏:全路径 + 是否展开(点「显示完整路径」后展开看全)。
            self._workdir_full = os.path.realpath(os.environ.get("WORK_ROOT") or os.getcwd())
            self._workdir_expanded = False
            # 三栏布局状态:目录默认收起(用户需求);文件预览未选文件时不可见。
            self._dir_collapsed = True
            self._has_filepreview = False
            self._fp_user_resized = False    # 用户是否手动拖过预览宽度(拖过就不再自动套 50%)
            self._fp_width_applied = False   # 是否已套过默认 50% 宽(避免每次 _sync 都覆盖)
            self._diff_change_widgets = []   # 当前 diff 预览里各改动块的 widget(供 ctrl+n/p 用 scroll_visible 定位)
            self._diff_cur = -1              # 当前所在改动块索引
            # 预览区搜索状态(Ctrl+S 内嵌搜索条):term / 每块命中区间 / 当前全局命中序号
            self._search_term = ""
            self._search_hits = []           # [(widget, [(s,e),...]), ...]
            self._search_idx = -1
            # git 改动集合(相对路径→状态码),用于目录树标色 + 预览 diff。非 git 仓库为空。
            self._git_changed = _collect_git_changes(self._workdir_full)
            self._git_branch = _collect_git_branch(self._workdir_full)
            # 自动刷新:记录当前预览的文件 + 其 diff 指纹;定时器轮询 git,有变化才重渲染。
            self._current_preview_path = None
            self._current_preview_sig = None
            self._preview_header_meta = None
            self._git_poll_timer = None
            # 切换工作目录成功后的回调(cli 侧用它按新根重建会话 system;可为 None)。
            self._on_workdir_change = on_workdir_change
            # 底栏 token 的数字来源(见 make_app docstring)。None 时退回只读环境变量
            # —— 那只在"刚发过请求且本轮还没开始"时才准,故 cli 侧总会传。
            self._token_info = token_info
            # 底部状态行:厂商名(读配置文件,不能每 0.04s 读一次 → 缓存在这里,由 _foot_reload_vendor 刷)
            # 与右侧文案的上一版(避免每 tick 都 update 触发无谓重绘)。
            self._foot_vendor = ""
            self._foot_last = None
            self._bg_last = None
            self._hint_group = None
            self._hint_lines = []
            # Ctrl+C 打断相关:abort_requested 标记本轮被用户取消;hint widget 结束后移除
            self._abort_requested = False
            self._abort_hint = None
            self._abort_target_block = None
            self._last_simplest_block = None
            # 输入框图片附件(缩略图栏):[{path,name,w,h,thumb,error}, ...]
            self._attachments = []
            self._att_sel = -1
            self._att_tiles = []
            self._att_cache = {}          # path -> 解码/缩略图缓存(按占位行顺序派生显示)

        # ---- 输入框图片附件:缩略图生成 / 栏刷新 / 预览 / 提交序列化 ----
        def _load_attachment_thumb(self, att):
            """把图片解码成 9×3 格缩略图(按当前主题底色做 contain 画布,不拉伸变形)。
            失败时保留尺寸/文件名供文字 chip 降级显示。"""
            try:
                from PIL import Image as _PILImage, ImageOps as _ImageOps
            except Exception as e:
                att["error"] = str(e)
                return
            p = str(att.get("path") or "")
            try:
                with _PILImage.open(p) as _src:
                    try:
                        im = _ImageOps.exif_transpose(_src)
                    except Exception:
                        im = _src
                    w, h = im.size
                    att["w"], att["h"] = int(w), int(h)
                    try:
                        from textual_image.widget import get_cell_size
                        cs = get_cell_size()
                        cw = int(cs.width or 10)
                        ch = int(cs.height or 20)
                    except Exception:
                        cw, ch = 10, 20
                    cw = max(4, min(cw, 64))
                    ch = max(8, min(ch, 128))
                    tw, th = 9 * cw, 3 * ch
                    bg_col = _pal.get("thumb_bg") or "#2a2e35"
                    _has_alpha = (im.mode in ("RGBA", "LA")
                                  or (im.mode == "P" and "transparency" in im.info))
                    src = im.convert("RGBA" if _has_alpha else "RGB")
                    src.thumbnail((tw, th), _PILImage.LANCZOS)
                    if _has_alpha:
                        bg = _PILImage.new("RGBA", (tw, th), bg_col)
                        bg.alpha_composite(src, ((tw - src.width) // 2,
                                                 (th - src.height) // 2))
                        att["thumb"] = bg.convert("RGB")
                    else:
                        bg = _PILImage.new("RGB", (tw, th), bg_col)
                        bg.paste(src, ((tw - src.width) // 2,
                                       (th - src.height) // 2))
                        att["thumb"] = bg
            except Exception as e:
                att["error"] = str(e) or "decode failed"

        def _attachment_for_path(self, path):
            """按路径取附件信息(含 9×3 缩略图),结果缓存在 self._att_cache。"""
            cache = self._att_cache
            if path in cache:
                return cache[path]
            att = {"path": path, "name": os.path.basename(path) or path,
                   "w": 0, "h": 0, "thumb": None, "error": ""}
            self._load_attachment_thumb(att)
            cache[path] = att
            return att

        def _refresh_attachments(self):
            """按 self._attachments 重建缩略图栏;无附件时折叠隐藏不占布局高度。"""
            try:
                bar = self.query_one("#attachbar", HorizontalScroll)
            except Exception:
                return
            try:
                bar.remove_children()
            except Exception:
                pass
            self._att_tiles = []
            if not self._attachments:
                self._att_sel = -1
                try:
                    bar.remove_class("shown")
                except Exception:
                    pass
                return
            if self._att_sel < 0 or self._att_sel >= len(self._attachments):
                self._att_sel = 0
            tiles = [AttachmentTile(self, i, att, classes="att-tile")
                     for i, att in enumerate(self._attachments)]
            self._att_tiles = tiles
            try:
                bar.add_class("shown")
                bar.mount_all(tiles)
            except Exception:
                pass

        def _sync_attachments_from_text(self, text=None):
            """从输入框文本里的 `📋 [图片]` 占位行派生缩略图栏(文本是唯一真相源:
            保留占位行位置/顺序、提交解析与原子删除完全沿用旧管线;缩略图只是可视化)。"""
            if text is None:
                try:
                    text = self.query_one("#input", ChatInput).text
                except Exception:
                    text = ""
            try:
                inp = self.query_one("#input", ChatInput)
                paths = inp._image_paths_from_text(text)
            except Exception:
                try:
                    from wchat_py import repl as _repl
                    prefix = _repl._PLACE_IMG
                except Exception:
                    prefix = "📋 [图片] "
                paths = []
                for ln in str(text or "").split("\n"):
                    try:
                        if ln.rstrip("\u200b").startswith(prefix):
                            p = _repl._placeholder_path(ln, prefix)
                            if p:
                                paths.append(p)
                    except Exception:
                        continue
            prev_paths = [a.get("path") for a in self._attachments]
            if paths == prev_paths:
                return
            prev_n = len(prev_paths)
            new_atts = [self._attachment_for_path(p) for p in paths]
            self._attachments = new_atts
            if not new_atts:
                self._att_sel = -1
            elif prev_n == 0 or len(new_atts) > prev_n:
                self._att_sel = len(new_atts) - 1
            elif self._att_sel >= len(new_atts):
                self._att_sel = len(new_atts) - 1
            elif self._att_sel < 0:
                self._att_sel = 0
            self._refresh_attachments()

        def _add_image_attachment(self, path):
            """在输入框当前光标处插入一行短图片占位(📋 [图N] / 📋 [图N] 名字)。
            去重后返回是否新增;显示占位同步驱动缩略图栏,真实路径留在隐藏映射。"""
            try:
                path = os.path.abspath(os.path.expanduser(str(path)))
            except Exception:
                return False
            if not path:
                return False
            try:
                inp = self.query_one("#input", ChatInput)
                added = inp.add_image_placeholder(path, source="file")
                self._sync_attachments_from_text(inp.text)
                if added and self._attachments:
                    self._select_attachment(len(self._attachments) - 1)
                elif not added:
                    for i, a in enumerate(self._attachments):
                        if a.get("path") == path:
                            self._select_attachment(i)
                            break
                return bool(added)
            except Exception:
                return False

        def _select_attachment(self, idx):
            if not (0 <= idx < len(self._attachments)):
                return
            self._att_sel = idx
            for i, t in enumerate(self._att_tiles or []):
                try:
                    t.set_selected(i == idx)
                except Exception:
                    pass

        def _remove_attachment(self, idx):
            """删除第 idx 个缩略图 = 删除输入框里对应的图片占位行(短占位/旧路径占位均可)。"""
            if not (0 <= idx < len(self._attachments)):
                return
            try:
                inp = self.query_one("#input", ChatInput)
                inp.remove_image_placeholder(idx)
                self._sync_attachments_from_text(inp.text)
                inp.focus()
            except Exception:
                pass

        def _clear_attachments(self):
            """清掉输入框里所有图片占位行并同步缩略图栏(测试/重置用)。"""
            try:
                inp = self.query_one("#input", ChatInput)
                inp.clear_image_placeholders()
                self._sync_attachments_from_text(inp.text)
            except Exception:
                self._attachments = []
                self._att_sel = -1
                self._refresh_attachments()

        def _open_image_att(self, att):
            try:
                self.push_screen(ImageModal(dict(att or {})))
            except Exception:
                pass

        def _open_image_preview(self, idx):
            if not (0 <= idx < len(self._attachments)):
                return
            self._open_image_att(self._attachments[idx])

        def _parse_user_echo_images(self, text):
            """用户消息文本 → (可显示正文, 图片路径列表)。
            支持:①实时原始输入里的 `📋 [图片] path` 占位行(变【图N】+缩略图);
            ②历史消息里的 `【图N】` + `用户粘贴的图片: path（指引）` + `[[IMGREF:...]]`
            (隐藏内部 caption/IMGREF 噪声,只留用户正文与【图N】);旧历史无标记也兼容。"""
            raw = str(text or "")
            try:
                from wchat_py import repl as _repl
                pre = _repl._PLACE_IMG
            except Exception:
                _repl = None
                pre = "📋 [图片] "
            lines = raw.split("\n")
            _pre_file = getattr(_repl, "_PLACE_FILE", "📋 [文件] ")
            _pre_skip = getattr(_repl, "_PLACE_SKIP", "📋 [跳过] ")
            _file_n = [0, 0]

            def _file_echo_line(ln):
                clean = ln.rstrip("\u200b")
                for _pre, _kind in ((_pre_file, 0), (_pre_skip, 1)):
                    if clean.startswith(_pre):
                        try:
                            p = (_repl._placeholder_path(ln, _pre) if _repl is not None
                                 else clean[len(_pre):].strip())
                        except Exception:
                            p = clean[len(_pre):].strip()
                        if not p:
                            return ""
                        _file_n[_kind] += 1
                        _nm = os.path.basename(p) or p
                        return ("【文件%d】 %s" if _kind == 0 else "【跳过%d】 %s") % (
                            _file_n[_kind], _nm)
                return None

            if any(ln.rstrip("\u200b").startswith(pre) for ln in lines):
                paths, out_lines = [], []
                for ln in lines:
                    if ln.rstrip("\u200b").startswith(pre):
                        try:
                            p = (_repl._placeholder_path(ln, pre) if _repl is not None
                                 else ln.rstrip("\u200b")[len(pre):].strip())
                        except Exception:
                            p = ln.rstrip("\u200b")[len(pre):].strip()
                        if p:
                            paths.append(p)
                            out_lines.append("【图%d】" % len(paths))
                        else:
                            out_lines.append("")
                    else:
                        _fe = _file_echo_line(ln)
                        out_lines.append(ln if _fe is None else _fe)
                return "\n".join(out_lines).strip("\n"), paths
            import re as _reo
            paths, out_lines = [], []

            def _file_block_name(nxt):
                s2 = str(nxt or "").strip()
                for _pre in ("(用户通过 @ 选择了文件:", "(用户选择了文件:"):
                    if not s2.startswith(_pre):
                        continue
                    rest = s2[len(_pre):].strip()
                    cut = -1
                    for _cup in ("(已自动转成", "（已自动转成", "(已转成", "（已转成",
                                 "(超过自动读取上限", "（超过自动读取上限",
                                 ";以下是", "；以下是"):
                        _ci = rest.find(_cup)
                        if _ci >= 0 and (cut < 0 or _ci < cut):
                            cut = _ci
                    if cut >= 0:
                        rest = rest[:cut]
                    elif rest.endswith((")", "）")):
                        rest = rest[:-1]
                    rest = rest.strip()
                    return os.path.basename(rest) or rest
                return ""

            _i = 0
            while _i < len(lines):
                ln = lines[_i]
                _s = ln.strip()
                if _s.startswith("用户粘贴的图片:"):
                    rest = _s[len("用户粘贴的图片:"):].strip()
                    cut = rest.find("（这张图已随本条消息附上")
                    if cut < 0:
                        cut = rest.find("（这张图本会话已经附上")
                    p = rest[:cut].strip() if cut >= 0 else rest
                    if p:
                        paths.append(p)
                    _i += 1
                    continue
                _fe = _file_echo_line(ln)
                if _fe is not None:
                    out_lines.append(_fe)
                    _i += 1
                    continue
                _fm = _reo.match(r"^【文件(\d+)】$", _s)
                if _fm and _i + 1 < len(lines):
                    _nm = _file_block_name(lines[_i + 1])
                    if _nm:
                        out_lines.append("【文件%s】 %s" % (_fm.group(1), _nm))
                        _i += 2
                        _has_body = ("以下是它的内容" in lines[_i - 1])
                        if not _has_body and _i < len(lines) and "以下是它的内容" in lines[_i]:
                            _has_body = True
                            _i += 1
                        if _has_body:
                            while _i < len(lines):
                                _cur = lines[_i]
                                _i += 1
                                if "[文件内容结束]" in _cur:
                                    break
                        continue
                _has_ref = "[[IMGREF:" in ln
                _ln2 = _reo.sub(r"\[\[IMGREF:[A-Za-z0-9_]+\]\]", "", ln).rstrip()
                if _has_ref and not _ln2.strip():
                    _i += 1
                    continue
                out_lines.append(_ln2)
                _i += 1
            while out_lines and not out_lines[-1].strip():
                out_lines.pop()
            return "\n".join(out_lines), paths

        def _mount_user_echo(self, text, *, history=False, force_scroll=False):
            """挂用户消息回显:无图走原 Static(零回归);有图用 UserImageMessage(正文+缩略图)。"""
            try:
                clean, paths = self._parse_user_echo_images(text)
                atts = [self._attachment_for_path(p) for p in paths] if paths else []
            except Exception:
                clean, atts = str(text or ""), []
            if not atts:
                if history:
                    self._mount(self._user_echo_text(clean), classes="userecho",
                                force_scroll=force_scroll)
                else:
                    self._mount(self._user_echo_text(clean), force_scroll=force_scroll)
                return
            try:
                do_follow = bool(force_scroll) or self._content_at_bottom()
                cls = "userecho imgecho" if history else "imgecho"
                if getattr(self, "_has_blocks", False):
                    cls += " blk"
                self._set_welcome(False)
                w = UserImageMessage(self._user_echo_text(clean), atts, self, classes=cls)
                self._content().mount(w)
                self._has_blocks = True
                if do_follow:
                    self._follow_scroll_end()
            except Exception:
                self._mount(self._user_echo_text(text),
                            classes="userecho" if history else "",
                            force_scroll=force_scroll)

        def _serialize_attachments(self, text):
            """兼容旧调用:图片占位行始终保留在输入框文本里,提交时无需再拼接。"""
            return text

        def compose(self) -> ComposeResult:
            # 三栏并置(左:目录 / 中:文件预览 / 右:#contentbox 内容区)。
            # 关键:#contentbox 的 id、父子关系、以及它的子件(#content/#welcome)**原样不动**,
            # 只是外面多包一层 #mainrow —— 大量现有测试按"恰好 1 个 #content / #contentbox"断言,
            # 多包一层不改变"唯一性"与层级,故不会撞破。输入区(#inputrow 等)仍在 mainrow 之外。
            with Horizontal(id="mainrow"):
                # 目录栏:默认收起(用户需求"目录区默认收起")。收起态由 #dirrail 窄条替代。
                with Vertical(id="dirbar", classes="collapsed"):
                    yield DirToggle(self._dir_title_text(), id="dirtitle")
                    yield DirTree(self._workdir_full, git_map=self._git_changed, id="dirtree")
                # 目录右侧分隔线(展开态才显示,拖拽改目录宽)
                yield SplitLine("dirbar", min_w=10, max_w=48, id="split1", classes="split hidden")
                # 收起态窄条:整条可点展开(占原分隔线位置)
                yield DirRail("▸", id="dirrail")
                # 文件预览栏:未选文件时不可见(display:none),选中后出现
                with Vertical(id="filepreview"):
                    with Horizontal(id="fphead"):
                        yield Static("", id="fptitle")
                        yield Static("✕", id="fpclose")
                    # 预览区搜索条(默认隐藏;Ctrl+S 呼出)。VSCode 式:输入框 + 计数 + 上一个/下一个/关闭。
                    with Horizontal(id="fpsearch"):
                        yield Static("搜", id="fpsearch_icon")
                        yield Input(id="fpsearch_input", placeholder="搜索(回车/↓ 下一个 · ↑ 上一个)")
                        yield Static("", id="fpsearch_count")
                        yield Static("↑", id="fpsearch_prev")
                        yield Static("↓", id="fpsearch_next")
                        yield Static("×", id="fpsearch_close")
                    yield _FastScroll(id="fpbody")
                # 预览右侧分隔线(有预览才显示,拖拽改预览宽)
                yield SplitLine("filepreview", min_w=20, right_min=40, max_frac=0.7, id="split2", classes="split hidden")
                with Vertical(id="contentbox"):
                    yield _FastScroll(id="content")
                    yield Static(self._welcome_text(), id="welcome")
            yield Static("", id="status")
            # 本会话后台进程栏(默认隐藏;有 run_in_background 进程时显示,行尾 × 停止)。
            yield BackgroundBar("", id="bgbar")
            # `/` 命令菜单:贴在输入框**正上方**的整宽带边框面板(默认隐藏,打 / 时弹出)。
            # 放 #status 与 #inputrow 之间 —— 出现时自然把内容区往上顶,像 claude code。
            # 面板复用于一级菜单与二级枚举菜单:顶部标题、中间 OptionList、底部快捷键提示。
            with Vertical(id="slashpanel"):
                yield Label("", id="slash_title")
                yield OptionList(id="slashlist")
                yield Label("", id="slash_hint")
            # 输入区 = 一个整体圆角框(方案 A):工作目录标题嵌在上边框(border_title,
            # 点击标题/上边框弹菜单);框内顶部留 1 行呼吸空间(见 CSS padding-top),
            # 下面才是 ＋ / ❯ / 输入框一行,避免标题与按钮上下贴太近。
            with InputFrame(id="inputrow"):
                yield HorizontalScroll(id="attachbar")
                with Horizontal(id="inputline"):
                    yield PlusButton("+", id="plusbtn")
                    yield Static("❯", id="prompt")
                    yield ChatInput(id="input", placeholder="请输入问题，回车发送")
            # 底部状态行(贴窗口最底):左「厂商 · model · think · effort」一组(可点),
            # 右侧留白后是上下文用量。恒常驻 —— 极简模式(-simplest)与窄屏都不隐藏。
            with Horizontal(id="footbar"):
                yield FootVendorBar("", id="foot_vendor")
                yield Static("·", id="foot_sep1", classes="footsep")
                yield FootModelBar("", id="foot_model")
                yield Static("·", id="foot_sep2", classes="footsep")
                yield FootThinkBar("", id="foot_think")
                yield Static("·", id="foot_sep3", classes="footsep")
                yield FootEffortBar("", id="foot_effort")
                yield Static("", id="foot_token")

        # ---- 三栏布局:目录收起 / 文件预览 的动作与状态同步 ----
        def _sync_panes(self):
            """按 _dir_collapsed / _has_filepreview 统一决定三条分隔线与两侧栏的显隐。
            (集中一处算,避免散落各处改 display 导致状态打架 —— 原型期踩过。)"""
            try:
                collapsed = self._dir_collapsed
                # 目录栏:收起态 width:0 消失,窄条 dirrail 顶上
                self.query_one("#dirbar").set_class(collapsed, "collapsed")
                self.query_one("#dirrail").set_class(collapsed, "shown")
                s1 = self.query_one("#split1")
                s1.set_class(collapsed, "hidden")
                fp = self.query_one("#filepreview")
                # 预览可见 = 有文件 且 目录未收起(目录收起时预览一并收)
                fp_visible = self._has_filepreview and not collapsed
                fp.set_class(fp_visible, "shown")
                # 首次打开预览且用户还没手动调过宽度 → 默认约屏宽 40%(并给主内容区
                # 留至少 40 列),避免预览占一半把对话区挤成窄条。用户拖过之后不再自动改。
                if fp_visible and not getattr(self, "_fp_user_resized", False):
                    try:
                        if getattr(self, "_fp_width_applied", False) is False:
                            _W = self.screen.size.width
                            _dir_w = 0
                            if not collapsed:
                                try:
                                    _dir_w = self.query_one("#dirbar").size.width
                                except Exception:
                                    _dir_w = 0
                                if not _dir_w:
                                    _dir_w = self._dir_default_width()
                            _target = max(20, int(_W * 0.40))
                            _cap = max(20, _W - _dir_w - 2 - 40)
                            fp.styles.width = min(_target, _cap)
                            self._fp_width_applied = True
                    except Exception:
                        pass
                s2 = self.query_one("#split2")
                s2.set_class(not fp_visible, "hidden")
            except Exception:
                pass

        def _git_poll_tick(self):
            """每 2 秒轮询 git(后台线程跑子进程,绝不阻塞主线程 UI/滚动)。

            · 分支名**始终**轮询(目录/预览收起时也要能动态看到 git checkout 变化);
            · 目录树改动状态 + 当前预览 diff 仅在「目录已展开 或 预览可见」时算;
            · 上一次没跑完则跳过(防线程堆积)。
            """
            try:
                if getattr(self, "_git_poll_busy", False):
                    return
                self._git_poll_busy = True
            except Exception:
                return
            _need_map = (not self._dir_collapsed) or self._has_filepreview

            def _worker():
                branch = None
                new_map = None
                preview = None
                root = self._workdir_full
                try:
                    branch = _collect_git_branch(root)
                    if _need_map:
                        new_map = _collect_git_changes(root)
                        # 预览指纹也在后台算(含 _git_diff 子进程),不占主线程
                        try:
                            if (self._has_filepreview and not self._dir_collapsed
                                    and self._current_preview_path):
                                _p = self._current_preview_path
                                if _file_kind(_p) not in ("image", "video"):
                                    _rel = os.path.relpath(str(_p), root)
                                    _st = new_map.get(_rel)
                                    _new_sig = None
                                    if _st:
                                        _dt, _ok = _git_diff(root, _rel)
                                        if _ok and _dt.strip():
                                            _new_sig = (_st, _dt)
                                    if _new_sig is None:
                                        try:
                                            _s = os.stat(str(_p))
                                            _new_sig = (_st, _s.st_mtime_ns, _s.st_size)
                                        except Exception:
                                            _new_sig = (_st,)
                                    preview = (_p, _new_sig)
                        except Exception:
                            preview = None
                except Exception:
                    pass
                try:
                    self.call_from_thread(self._apply_git_poll, new_map, preview,
                                           branch, self._workdir_full)
                except Exception:
                    try:
                        self._git_poll_busy = False
                    except Exception:
                        pass

            try:
                import threading as _th
                _th.Thread(target=_worker, daemon=True).start()
            except Exception:
                self._git_poll_busy = False

        def _apply_git_poll(self, new_map, preview, branch=None, root=None):
            """后台轮询结果回主线程:分支变化即时刷新工作目录栏;改动映射/预览照旧。"""
            try:
                _stale = (root is not None and root != self._workdir_full)
                if _stale:
                    try:
                        self._git_poll_busy = False
                    except Exception:
                        pass
                    return
                if branch is not None and branch != getattr(self, "_git_branch", ""):
                    self._git_branch = branch
                    self._refresh_workdir()
                if new_map is not None and new_map != self._git_changed:
                    self._git_changed = new_map
                    try:
                        tree = self.query_one("#dirtree")
                        tree.git_map = new_map
                        tree._rebuild_dir_map()
                        tree.refresh()
                    except Exception:
                        pass
                if preview:
                    _p, _new_sig = preview
                    if _new_sig != self._current_preview_sig:
                        # 搜索条打开时**不**重渲染预览:重渲染会 remove 旧块 + mount 新块,
                        # 把搜索高亮和当前命中块引用全部冲掉、滚动也被 _show_file_preview
                        # 的 preserve 重置 → 表现为"搜到的东西一刷新就没了/只能看到视窗内"。
                        # 用户正在搜索时暂停刷新,关掉搜索条后下一轮轮询会自然补上最新内容。
                        _searching = False
                        try:
                            _searching = self.query_one("#fpsearch").has_class("open")
                        except Exception:
                            _searching = False
                        if not _searching:
                            self._show_file_preview(_p, preserve=True)
            except Exception:
                pass
            finally:
                self._git_poll_busy = False

        def _dir_default_width(self):
            """目录栏展开态默认宽度 = 屏宽 27%(约 25%~30%),钳在 12~40 之间。"""
            try:
                w = int(self.screen.size.width * 0.27)
            except Exception:
                w = 24
            return max(12, min(40, w))

        def action_toggle_dir(self):
            """收起/展开目录栏(点标题条 ▾ 或 窄条 ▸ 触发)。"""
            self._dir_collapsed = not self._dir_collapsed
            # 收起:清内联宽度让 CSS .collapsed{width:0} 生效;展开:设屏宽 27% 的默认宽。
            # (内联 width 优先级高于 CSS,不清会"拖过之后收不起";展开不设会一直停在窄/旧宽)
            try:
                bar = self.query_one("#dirbar")
                if self._dir_collapsed:
                    bar.styles.width = None
                else:
                    bar.styles.width = self._dir_default_width()
            except Exception:
                pass
            self._sync_panes()

        def action_close_filepreview(self):
            self._has_filepreview = False
            self._diff_change_widgets = []
            self._diff_cur = -1
            self._sync_panes()

        def on_key(self, event):
            """预览可见时的快捷操作:
            - Esc:搜索条打开时先关搜索条;否则关预览(仅预览可见且目录展开时消费)
            - ctrl+n / ctrl+p:跳到下一个/上一个改动块(Mac 无可靠 Alt,故用 ctrl 组合,priority 抢占)
            仅当预览可见时消费。"""
            try:
                if not (self._has_filepreview and not self._dir_collapsed):
                    return
                # 搜索条打开时:Esc 关搜索条;↑/↓ 在命中间跳转(不抢输入框普通字符)。
                _sopen = False
                try:
                    _sopen = self.query_one("#fpsearch").has_class("open")
                except Exception:
                    _sopen = False
                if _sopen:
                    if event.key == "escape":
                        self._search_close()
                        event.stop()
                        event.prevent_default()
                        return
                    if event.key == "down":
                        self._search_step(1)
                        event.stop()
                        event.prevent_default()
                        return
                    if event.key == "up":
                        self._search_step(-1)
                        event.stop()
                        event.prevent_default()
                        return
                if event.key == "escape":
                    self.action_close_filepreview()
                    event.stop()
                    event.prevent_default()
                    return
            except Exception:
                pass
                pass

        def action_jump_change_next(self):
            """跳到下一处改动(ctrl+n)。预览没开或无改动块时不消费。"""
            if self._has_filepreview and not self._dir_collapsed and self._diff_change_widgets:
                self._jump_change(1)

        def action_jump_change_prev(self):
            """跳到上一处改动(ctrl+p)。"""
            if self._has_filepreview and not self._dir_collapsed and self._diff_change_widgets:
                self._jump_change(-1)

        def action_search_preview(self):
            """预览区搜索(ctrl+s):呼出内嵌搜索条(VSCode 式),聚焦输入框。
            仅预览可见且内容不是图片/视频时消费。"""
            if not (self._has_filepreview and not self._dir_collapsed):
                return
            try:
                if _file_kind(getattr(self, "_current_preview_path", "") or "") in ("image", "video"):
                    return
                self.query_one("#fpsearch").add_class("open")
                _inp = self.query_one("#fpsearch_input", Input)
                _inp.focus()
            except Exception:
                pass

        def _search_state_reset(self):
            """清空搜索状态 + 撤销所有高亮 + 隐藏搜索条 + 焦点回输入框。"""
            self._search_term = ""
            self._search_hits = []      # [(widget, [(s,e),...]), ...] 每块及其命中区间
            self._search_idx = -1       # 当前第几个命中(全局)
            try:
                for w in self.query("#fpbody _CodeStatic"):
                    try:
                        w.clear_highlight()
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                self.query_one("#fpsearch").remove_class("open")
                self.query_one("#fpsearch_count", Static).update("")
            except Exception:
                pass
            self._focus_input_later()

        def _search_close(self):
            """× / Esc:关闭搜索条并清高亮。"""
            self._search_state_reset()

        def _search_run(self, term):
            """按 term 重新计算全量命中并渲染(全淡黄 + 当前亮黄),默认定位第一个。"""
            try:
                self._search_term = term or ""
                self._search_hits = []
                self._search_idx = -1
                blocks = [w for w in self.query("#fpbody _CodeStatic")]
                if not term:
                    for w in blocks:
                        try:
                            w.clear_highlight()
                        except Exception:
                            pass
                    self.query_one("#fpsearch_count", Static).update("")
                    return
                for w in blocks:
                    try:
                        ms = w.find_all(term)
                    except Exception:
                        ms = []
                    if ms:
                        self._search_hits.append((w, ms))
                total = sum(len(ms) for _w, ms in self._search_hits)
                if total == 0:
                    for w in blocks:
                        try:
                            w.clear_highlight()
                        except Exception:
                            pass
                    self.query_one("#fpsearch_count", Static).update("无结果")
                    return
                self._search_goto(0)
            except Exception:
                pass

        def _search_goto(self, idx):
            """定位到第 idx 个命中(全局序):该命中亮黄、同块其它命中淡黄,其余块全淡黄;滚到该命中。"""
            try:
                flat = []
                for w, ms in self._search_hits:
                    for k, (s, e) in enumerate(ms):
                        flat.append((w, k, s, e))
                n = len(flat)
                if n == 0:
                    return
                idx = idx % n
                self._search_idx = idx
                # 逐块重绘:当前块的当前命中亮黄,其余淡黄;非当前块全淡黄
                cur_w, cur_k = flat[idx][0], flat[idx][1]
                for w, ms in self._search_hits:
                    try:
                        w.render_matches(ms, current=(cur_k if w is cur_w else None))
                    except Exception:
                        pass
                self.query_one("#fpsearch_count", Static).update("%d/%d" % (idx + 1, n))
                # 滚到当前命中所在行。用「前面兄弟块高度累加」算块的内容偏移,**不用 region.y**
                # (region.y 是当前屏幕坐标、随滚动变化,且布局未刷新时是旧值 → 连续跳转会累积错位,
                #  实测真实 app 里按几次"下一个"后命中就跑到视窗外了)。size.height 与滚动无关,稳定。
                _w, _k, _s, _e = flat[idx]
                body = self.query_one("#fpbody", VerticalScroll)
                line = _w.line_of_offset(_s)
                try:
                    off = 0
                    _found = False
                    for _ch in body.children:
                        if _ch is _w:
                            _found = True
                            break
                        off += int(getattr(_ch.size, "height", 0) or 0)
                    if not _found:
                        # 块已不在 DOM(极端竞态):退回 region 方案
                        off = int(_w.region.y - body.region.y + body.scroll_y) if _w.region.y is not None else 0
                    body.scroll_to(y=max(0, off + max(0, line - 3)), animate=False, immediate=True)
                except Exception:
                    pass
            except Exception:
                pass

        def _search_step(self, step):
            """下一个(+1)/上一个(-1)。"""
            if self._search_hits and self._search_idx >= 0:
                self._search_goto(self._search_idx + step)

        def on_input_changed(self, event):
            """搜索框输入变化 → 实时重算命中。"""
            try:
                if getattr(event, "input", None) is not None and event.input.id == "fpsearch_input":
                    self._search_run(event.value)
            except Exception:
                pass

        def on_input_submitted(self, event):
            """搜索框回车 → 跳下一个。"""
            try:
                if getattr(event, "input", None) is not None and event.input.id == "fpsearch_input":
                    self._search_step(1)
            except Exception:
                pass

        # 预览区类型标签(常见扩展名给个短名称,没有就退回大写后缀)
        _PREVIEW_LANG = {
            "py": "Python", "md": "Markdown", "markdown": "Markdown",
            "json": "JSON", "yaml": "YAML", "yml": "YAML",
            "js": "JavaScript", "ts": "TypeScript", "jsx": "JSX", "tsx": "TSX",
            "html": "HTML", "css": "CSS", "scss": "SCSS",
            "sh": "Shell", "bash": "Shell", "zsh": "Shell", "fish": "Shell",
            "toml": "TOML", "ini": "INI", "cfg": "Config", "conf": "Config",
            "txt": "Text", "rst": "reST", "sql": "SQL", "go": "Go", "rs": "Rust",
            "java": "Java", "c": "C", "h": "C", "cpp": "C++", "rb": "Ruby",
            "lua": "Lua", "xml": "XML", "svg": "SVG", "lock": "Lock",
        }

        def _preview_lang_label(self, path):
            ext = os.path.splitext(str(path or ""))[1].lower().lstrip(".")
            if not ext:
                return "Text"
            return self._PREVIEW_LANG.get(ext, ext.upper())

        def _preview_display_path(self, path):
            """预览文件相对工作根的路径;在工作根外则保留原路径。"""
            raw = str(path or "")
            root = getattr(self, "_workdir_full", "") or ""
            if root:
                try:
                    rel = os.path.relpath(raw, root).replace(os.sep, "/")
                    if rel != ".." and not rel.startswith("../"):
                        return rel
                except Exception:
                    pass
            return raw.replace(os.sep, "/")

        def _set_preview_header(self, *, path, kind="text", line_count=None,
                                status=None, diff_cur=None, diff_total=None, note=None):
            """设置预览页签头:第 1 行文件名(+ git 状态标记),第 2 行目录/类型/行数/diff 语音。
            头只在 #fphead 里,正文直接从代码开始(不再在第一行重复路径)。"""
            self._preview_header_meta = {
                "path": str(path or ""), "kind": kind, "line_count": line_count,
                "status": status, "diff_cur": diff_cur, "diff_total": diff_total,
                "note": note,
            }
            self._refresh_preview_header()

        def _refresh_preview_header(self):
            meta = getattr(self, "_preview_header_meta", None)
            if not meta:
                return
            try:
                from rich.text import Text as _T
                path = meta.get("path") or ""
                kind = meta.get("kind") or "text"
                shown = self._preview_display_path(path)
                base = os.path.basename(shown.rstrip("/")) or shown or "?"
                dirn = os.path.dirname(shown)
                h = _T()
                # 文件名不写死颜色:继承 #fptitle 的亮度(#filepreview:focus-within 时更亮)
                h.append(base, style="bold")
                st = meta.get("status")
                if kind == "text" and st:
                    mark, color = _git_mark(st)
                    if mark:
                        h.append("  " + mark, style="bold " + (color or _pal["text_value"]))
                h.append("\n")
                parts = []   # (text, style)
                if dirn and dirn != ".":
                    parts.append((dirn, _pal["muted"]))
                if kind == "image":
                    parts.append(("图片", _pal["preview_meta"]))
                elif kind == "video":
                    parts.append(("视频", _pal["preview_meta"]))
                else:
                    parts.append((self._preview_lang_label(path), _pal["preview_meta"]))
                    if meta.get("line_count") is not None:
                        parts.append(("%d 行" % int(meta["line_count"]), _pal["muted"]))
                dt = meta.get("diff_total")
                if dt is not None:
                    parts.append(("diff vs HEAD", _pal["preview_meta"]))
                    if dt > 0:
                        cur = meta.get("diff_cur")
                        cur = 0 if cur is None or cur < 0 else cur
                        parts.append(("改动 %d/%d" % (cur + 1, dt), _pal["accent"]))
                        if dt > 1:
                            parts.append(("ctrl+n/p 跳转", _pal["muted"]))
                if meta.get("note"):
                    parts.append((str(meta["note"]), _pal["muted"]))
                for i, (txt, sty) in enumerate(parts):
                    if i:
                        h.append(" · ", style=_pal["dot_sep"])
                    h.append(txt, style=sty)
                self.query_one("#fptitle", Static).update(h)
            except Exception:
                pass

        def _jump_change(self, step):
            """在 diff 的改动块之间跳转(按 widget 的 scroll_visible 精确定位,不受软换行影响)。"""
            try:
                wl = self._diff_change_widgets or []
                if not wl:
                    return
                n = len(wl)
                self._diff_cur = (self._diff_cur + step) % n
                wl[self._diff_cur].scroll_visible(animate=False, top=True, immediate=True)
                meta = dict(getattr(self, "_preview_header_meta", None) or {})
                if meta:
                    meta["diff_cur"] = self._diff_cur
                    meta["diff_total"] = n
                    self._preview_header_meta = meta
                    self._refresh_preview_header()
            except Exception:
                pass

        def _open_preview_path_dir(self, path):
            """打开某文件所在的目录(图片/视频预览底部的「打开所在目录」按钮)。"""
            try:
                _open_path_in_file_manager(os.path.dirname(os.path.abspath(str(path))))
            except Exception:
                pass

        def _fit_image_cells(self, im, avail_w, avail_h):
            """按原图像素与可用区像素,算一个等比、且不放大超原图的显示格数 (w,h)。
            avail_w/avail_h 是预览区可用格数;终端每格约 10x20 像素(非等比)。"""
            try:
                from textual_image.widget import get_cell_size
                cs = get_cell_size()
                cw, ch = cs.width or 10, cs.height or 20
            except Exception:
                cw, ch = 10, 20
            iw, ih = im.size  # 原像素
            # 可用区像素
            max_px_w = max(1, avail_w) * cw
            max_px_h = max(1, avail_h) * ch
            # 目标像素:不超过原图,也不超过可用区
            tw = min(iw, max_px_w)
            th = tw * ih / iw if iw else ih
            if th > max_px_h:
                th = max_px_h
                tw = th * iw / ih if ih else iw
            # 转格数(向下取整,至少 1)
            w_cells = max(1, int(tw / cw))
            h_cells = max(1, int(th / ch))
            return w_cells, h_cells

        def _preview_image(self, path, body):
            """图片预览:AutoImage 自动选后端(支持 Kitty 显真图,否则降级半格字符画)。
            底部放「打开所在目录」按钮(降级成字符画时也能用)。返回 True 表示已处理。"""
            try:
                from PIL import Image as _PILImage
                _configure_textual_image_probe()
            except Exception:
                return False
            try:
                im = _PILImage.open(str(path))
                im.load()
            except Exception:
                return False
            try:
                self._current_preview_path = str(path)
                try:
                    _s = os.stat(str(path))
                    self._current_preview_sig = ("img", _s.st_mtime_ns, _s.st_size)
                except Exception:
                    self._current_preview_sig = ("img",)
                self._set_preview_header(path=path, kind="image")
                img = _make_textual_image(im)
                # 按原图与可用区算等比格数(不放大超原图 → 不糊),并水平居中。
                _wc = _hc = None
                try:
                    _aw = max(10, body.size.width - 2)
                    _ah = max(6, body.size.height - 4)   # 留出按钮/边距
                    _wc, _hc = self._fit_image_cells(im, _aw, _ah)
                    img.styles.width = _wc
                    img.styles.height = _hc
                except Exception:
                    img.styles.width = "auto"
                    img.styles.height = "auto"
                # margin: 上1;水平居中用左 margin。若此刻容器宽度已知(切换图片场景),
                # 直接算好再挂 → 避免"先贴左再弹中间"的抖动;首次未知才用布局后回调兜底。
                _aw_now = body.size.width
                if _aw_now > (_wc or 0) > 0:
                    img.styles.margin = (1, 0, 0, max(0, (_aw_now - _wc) // 2))
                    _need_center = False
                else:
                    img.styles.margin = (1, 0, 0, 0)
                    _need_center = True
                img.add_class("pvimg")
                # 打开目录按钮放最上方(与视频预览统一:顶部按钮,下方图)。
                body.mount(PreviewAction("▸ 打开所在目录", str(path), classes="pvact"))
                body.mount(img)

                def _center_img():
                    try:
                        _aw = body.size.width
                        _iw = img.size.width
                        if _aw > _iw > 0:
                            img.styles.margin = (1, 0, 0, max(0, (_aw - _iw) // 2))
                    except Exception:
                        pass
                if _need_center:
                    try:
                        self.call_after_refresh(_center_img)
                    except Exception:
                        _center_img()
                self._reset_preview_scroll(body)
                self._has_filepreview = True
                self._sync_panes()
                return True
            except Exception:
                return False

        def _preview_video(self, path, body):
            """视频预览:有 ffmpeg → 后台抽首帧当图片显示(不阻塞 UI);无 ffmpeg → 提示不支持。
            都带打开目录按钮。"""
            try:
                self._current_preview_path = str(path)
                try:
                    _s = os.stat(str(path))
                    self._current_preview_sig = ("video", _s.st_mtime_ns, _s.st_size)
                except Exception:
                    self._current_preview_sig = ("video",)
                self._set_preview_header(path=path, kind="video")
                if _ffmpeg_available():
                    # 先占位,抽帧放后台线程(否则 ffmpeg 同步阻塞会把整个 UI 卡住,最多 20 秒)。
                    _placeholder = Static(Text("（正在抽取首帧…）", style=_pal["faint"]))
                    body.mount(_placeholder)
                    _p = str(path)
                    _frame_dir = _video_frame_dir()

                    def _worker():
                        frame = _video_first_frame(_p, _frame_dir)
                        try:
                            self.call_from_thread(self._finish_video_frame, _p, frame, _placeholder)
                        except Exception:
                            pass

                    try:
                        import threading as _th
                        _th.Thread(target=_worker, daemon=True).start()
                    except Exception:
                        # 起不了线程就退回同步(至少能出图,只是会卡一下)
                        self._finish_video_frame(_p, _video_first_frame(_p, _frame_dir), _placeholder)
                else:
                    body.mount(Static(Text(
                        "此环境无 ffmpeg，无法预览视频画面。\n"
                        "安装 ffmpeg 后可显示首帧：macOS `brew install ffmpeg` / Linux `apt install ffmpeg`",
                        style=_pal["muted"])))
                body.mount(PreviewAction("▸ 打开所在目录", str(path), classes="pvact"))
                self._reset_preview_scroll(body)
                self._has_filepreview = True
                self._sync_panes()
                return True
            except Exception:
                return False

        def _finish_video_frame(self, path, frame, placeholder):
            """后台抽帧完成后回主线程挂图(替换占位 Static)。"""
            try:
                body = self.query_one("#fpbody", VerticalScroll)
                # 若用户已切到别的文件,丢弃本次结果
                if self._current_preview_path != path:
                    return
                try:
                    placeholder.remove()
                except Exception:
                    pass
                if not frame:
                    body.mount(Static(Text("（ffmpeg 抽帧失败，无法预览画面）", style=_pal["faint"])))
                    return
                try:
                    from PIL import Image as _PILImage
                    _configure_textual_image_probe()
                    im = _PILImage.open(frame)
                    im.load()
                    img = _make_textual_image(im)
                    try:
                        _aw = max(10, body.size.width - 2)
                        _ah = max(6, body.size.height - 6)
                        _wc, _hc = self._fit_image_cells(im, _aw, _ah)
                        img.styles.width = _wc
                        img.styles.height = _hc
                    except Exception:
                        img.styles.width = "auto"
                        img.styles.height = "auto"
                    # 水平居中:容器宽度已知时直接算好再挂(避免抖动),否则布局后回调兜底。
                    _aw_now = body.size.width
                    _wc_now = _wc if isinstance(_wc, int) else 0
                    if _aw_now > _wc_now > 0:
                        img.styles.margin = (1, 0, 0, max(0, (_aw_now - _wc_now) // 2))
                    else:
                        img.styles.margin = (1, 0, 0, 0)
                    img.add_class("pvimg")
                    body.mount(img)

                    def _center_vimg():
                        try:
                            _aw = body.size.width
                            _iw = img.size.width
                            if _aw > _iw > 0:
                                img.styles.margin = (1, 0, 0, max(0, (_aw - _iw) // 2))
                        except Exception:
                            pass
                    # 总是再兜一次(抽帧回来的时机/尺寸可能有偏差)
                    try:
                        self.call_after_refresh(_center_vimg)
                    except Exception:
                        _center_vimg()
                    body.mount(Static(Text("（视频首帧预览）", style=_pal["faint"])))
                except Exception:
                    body.mount(Static(Text("（首帧已抽取但显示失败）", style=_pal["faint"])))
            except Exception:
                pass

        def _show_file_preview(self, path, *, preserve=False):
            """预览栏显示文件:图片/视频走专用渲染,其余按改动/静态文本显示。
            超大文本截断,避免整块渲染卡死。

            preserve=True(自动刷新用):重渲染后跳回**当前所在改动块**(而非首个),
            避免定时刷新把用户正在看的位置抖掉。"""
            try:
                # 换文件(非自动刷新)时:旧块会被 remove,搜索里存的块引用会失效 → 清掉搜索状态。
                # (自动刷新 preserve=True 的路径下,搜索框打开时 _apply_git_poll 已跳过重渲染,
                #   不会走到这里重建块,故不会误清正在用的搜索。)
                if not preserve and getattr(self, "_search_hits", None):
                    _sopen = False
                    try:
                        _sopen = self.query_one("#fpsearch").has_class("open")
                    except Exception:
                        _sopen = False
                    if _sopen:
                        self._search_state_reset()
            except Exception:
                pass
            try:
                MAX_LINES = 6000
                rel = None
                try:
                    rel = os.path.relpath(str(path), self._workdir_full)
                except Exception:
                    rel = None
                st = self._git_changed.get(rel) if rel else None
                _prev_cur = self._diff_cur   # 记住刷新前的改动块索引(供 preserve 跳回)

                body = self.query_one("#fpbody", VerticalScroll)
                body.remove_children()

                # —— 图片/视频:专用渲染(不按文本读) ——
                _kind = _file_kind(path)
                if _kind == "image":
                    if self._preview_image(path, body):
                        return
                    # 图片渲染失败(缺 textual-image / PIL 打不开):明确提示 + 打开目录,
                    # 绝不按文本读到二进制乱码。
                    self._current_preview_path = str(path)
                    self._set_preview_header(path=path, kind="image")
                    body.mount(PreviewAction("▸ 打开所在目录", str(path), classes="pvact"))
                    body.mount(Static(Text("无法预览此图片(文件损坏或当前终端/组件不支持)。",
                                           style=_pal["muted"])))
                    self._reset_preview_scroll(body)
                    self._has_filepreview = True
                    self._sync_panes()
                    return
                elif _kind == "video":
                    if self._preview_video(path, body):
                        return

                # —— 有改动:显示 diff ——
                if st:
                    diff_text, ok = _git_diff(self._workdir_full, rel)
                    if ok and diff_text.strip():
                        self._current_preview_path = str(path)
                        self._current_preview_sig = (st, diff_text)   # 指纹:状态+diff 文本,变了才需重渲染
                        _lex = os.path.splitext(str(path))[1].lstrip(".") or "text"
                        _blocks = _diff_to_text(diff_text, _lex)   # [(Text, is_change)]
                        # 每块一个 Static;改动块的 widget 单独收起来,供 ctrl+n/p 用 scroll_visible 精确定位
                        # (用 widget 定位而非行号:diff 文本会软换行,逻辑行号≠物理行,scroll_to 会歪)。
                        _change_widgets = []
                        for _btxt, _is_change in _blocks:
                            _w = _CodeStatic(text=_btxt)
                            body.mount(_w)
                            if _is_change:
                                _change_widgets.append(_w)
                        self._diff_change_widgets = _change_widgets
                        # preserve 时跳回旧索引(若仍有效),否则回首个
                        if preserve and 0 <= _prev_cur < len(_change_widgets):
                            self._diff_cur = _prev_cur
                        else:
                            self._diff_cur = 0 if _change_widgets else -1
                        self._set_preview_header(
                            path=path, kind="text", status=st,
                            diff_cur=self._diff_cur,
                            diff_total=len(_change_widgets))
                        # 自动定位:preserve 跳回原改动块,否则首处。用 widget 定位,精确。
                        # 有改动块 → 定位到块(不再归零,归零会与定位打架);无改动块 → 归零到顶。
                        if _change_widgets:
                            _target_idx = self._diff_cur if preserve else 0
                            _tw = _change_widgets[_target_idx]
                            def _scroll_to():
                                try:
                                    body.scroll_to_widget(_tw, top=True, animate=False)
                                except Exception:
                                    try:
                                        _tw.scroll_visible(animate=False, top=True, immediate=True)
                                    except Exception:
                                        pass
                            try:
                                self.call_after_refresh(_scroll_to)
                            except Exception:
                                _scroll_to()
                        else:
                            self._reset_preview_scroll(body)
                        self._has_filepreview = True
                        self._sync_panes()
                        return
                    # diff 拿不到(如未跟踪文件无 HEAD 版本)→ 落到静态内容,但标注状态
                    _fallback_note = "无 diff · 显示当前内容"
                else:
                    _fallback_note = None

                # —— 无改动 / 回退:显示静态内容 ——
                self._current_preview_path = str(path)
                try:
                    _stt = os.stat(str(path))
                    self._current_preview_sig = (st, _stt.st_mtime_ns, _stt.st_size)
                except Exception:
                    self._current_preview_sig = (st,)
                try:
                    from itertools import islice as _islice
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        lines = list(_islice(f, MAX_LINES + 1))
                except Exception as e:
                    self._set_preview_header(path=path, kind="text", status=st,
                                             note="无法读取: %s" % e)
                    body.mount(Static(Text("无法读取该文件: %s" % e, style=_pal["red"])))
                    self._has_filepreview = True
                    self._sync_panes()
                    return
                truncated = len(lines) > MAX_LINES
                lines = lines[:MAX_LINES]
                code = "".join(lines)
                lexer = os.path.splitext(str(path))[1].lstrip(".") or "text"
                _prose = lexer.lower() in ("md", "markdown", "txt", "rst", "text", "adoc")
                _note = _fallback_note
                if truncated:
                    _note = ("仅显示前 %d 行" % MAX_LINES) if not _note \
                        else (_note + " · 仅显示前 %d 行" % MAX_LINES)
                # 代码不软折行时,若存在超宽行则在页签头标注「↔ 横滚」,
                # 让用户知道右边界不是丢内容,而是可以横向滚动查看。
                try:
                    if not _prose:
                        from wchat_py.render import display_width as _dw
                        _avail = int(body.content_size.width or body.size.width or 0)
                        if _avail > 0:
                            _lim = max(10, _avail - 5)
                            if any(_dw(ln.rstrip("\n")) > _lim for ln in lines):
                                _note = (_note + " · ↔ 横滚") if _note else "↔ 横滚"
                except Exception:
                    pass
                self._set_preview_header(path=path, kind="text", line_count=len(lines),
                                         status=st, note=_note)
                # 用可选中复制的 _CodeStatic(按统一低饱和色板渲成 Text,带 offset)。
                # Markdown/txt 等说明文本按宽度软折行;代码保持 1 行 1 行号 + 横向滚动。
                body.mount(_CodeStatic(code, lexer,
                                       width=(body.content_size.width or body.size.width or 0) or None,
                                       wrap=_prose))
                self._reset_preview_scroll(body)
                self._has_filepreview = True
                self._sync_panes()
            except Exception:
                pass

        def _reset_preview_scroll(self, body):
            """换文件后滚动位置归零(否则新文件沿用上一个文件的 scroll_y)。
            立即 + 布局稳定后(call_after_refresh)各一次。_CodeStatic 现在按调用方传入的
            真实宽度一次渲好(见其 __init__ 的 width 参数),不再二次重渲,故两次归零足够。"""
            def _go():
                try:
                    body.scroll_home(animate=False)
                except Exception:
                    try:
                        body.scroll_to(y=0, animate=False)
                    except Exception:
                        pass
            _go()
            try:
                self.call_after_refresh(_go)
            except Exception:
                pass

        def on_click(self, event):
            wid = getattr(getattr(event, "widget", None), "id", None)
            if wid == "fpclose":
                try:
                    event.stop()
                except Exception:
                    pass
                self.action_close_filepreview()
            elif wid in ("fpsearch_prev", "fpsearch_next", "fpsearch_close"):
                try:
                    event.stop()
                except Exception:
                    pass
                if wid == "fpsearch_prev":
                    self._search_step(-1)
                elif wid == "fpsearch_next":
                    self._search_step(1)
                else:
                    self._search_close()

        def on_directory_tree_file_selected(self, event):
            """点目录树里的文件 → 在预览栏显示。目录收起时不响应(预览也收着)。"""
            if self._dir_collapsed:
                return
            try:
                self._show_file_preview(getattr(event, "path", None))
            except Exception:
                pass

        async def on_event(self, event):
            """应用级接管终端**粘贴/拖拽**:无论焦点在不在输入框,都把 Paste 内容送进 #input。

            为什么需要(用户实报):从文件管理器把文件/图片**拖拽**进 wchat,非 TUI(PTK inline,
            没有鼠标捕获)由终端把路径当"粘贴"插进输入框;而 TUI 是 Textual 全屏,App 的 on_event
            会把 Paste **只转给当前焦点控件** —— 焦点若不在输入框,Paste 就落到别处、输入框收不到,
            现象是"拖了个寂寞"。这里在 App 层拦下 Paste,直接喂给 ChatInput 的粘贴处理(单行路径=
            插入;多行=占位;空=抓图,全沿用原语义),再回焦输入框。

            仅在**主屏**(screen_stack 只有 1 层,无弹窗)时接管:InputModal/HistoryPickModal 里也有
            Input,那些场景的粘贴应归弹窗自己的输入框,不能被这里抢走。
            """
            try:
                from textual import events as _ev
            except Exception:
                _ev = None
            if _ev is not None and isinstance(event, _ev.Paste) \
                    and not getattr(event, "is_forwarded", False):
                try:
                    _base_only = len(self.screen_stack) == 1
                except Exception:
                    _base_only = True
                if _base_only:
                    try:
                        _inp = self.query_one("#input", ChatInput)
                        await _inp._on_paste(event)      # 复用其单行插入/多行占位/空粘贴抓图语义
                        try:
                            _inp.focus()
                        except Exception:
                            pass
                        return
                    except Exception:
                        pass
            await super().on_event(event)

        # ---- 空态欢迎提示 ----
        @staticmethod
        def _welcome_text():
            """空态欢迎:只保留紫色 ▍ 标题 + 一句副标题,逐行居中对称;
            两行之间空一行留出呼吸空间。颜色来自当前主题 _pal,黑白终端都稳定可读。"""
            t = Text()
            t.append("▍ ", style="bold " + _pal["accent"])
            t.append("欢迎使用 WCHAT", style="bold " + _pal["welcome_title"])
            t.append("\n\n")
            t.append("开始对话，直接输入问题", style=_pal["welcome_body"])
            return t

        def _set_welcome(self, show):
            """切换空态欢迎:#contentbox 加/去 .empty 类 → 藏 #content、亮 #welcome(见 CSS)。
            幂等;拿不到控件(极早期/已卸载)时静默跳过,绝不因提示而崩。"""
            try:
                self.query_one("#contentbox").set_class(bool(show), "empty")
            except Exception:
                pass

        # ---- `/` 命令菜单(一级命令列表 + 二级枚举菜单) ----
        def _slash_is_open(self):
            return getattr(self, "_slash_open", False)

        def _slash_set_labels(self, title, hint):
            try:
                self.query_one("#slash_title", Label).update(Text(title or ""))
                self.query_one("#slash_hint", Label).update(Text(hint or "", style=_pal["faint"]))
            except Exception:
                pass

        # 选中项文字用的紫色(对标 claude code:选中那行整行文字变紫,不用背景/加粗)
        _SLASH_SEL_COLOR = _pal["accent"]

        def _slash_item_text(self, item, selected=False):
            """渲染一行文案(无编号,像 claude code):命令名(左列,按 _slash_namew 补齐) +
            描述(右列,对齐同一列)。**选中时整行(名字+描述)文字变紫**(claude code 的做法),
            不铺背景、不加粗。"""
            t = Text()
            _col = self._SLASH_SEL_COLOR if selected else ""
            if getattr(self, "_slash_level", 1) == 2:
                _val, label, desc = item
                t.append(label, style=_col)
                if desc:
                    t.append("   ")
                    t.append(desc, style=(_col if selected else "dim"))
            else:
                name, desc, _kind, _opts = item
                w = getattr(self, "_slash_namew", 0) or len(name)
                t.append(name.ljust(w), style=_col)
                t.append("  ")
                t.append(desc, style=(_col if selected else "dim"))
            return t

        def _slash_colorize(self):
            """按当前 ol.highlighted 重画所有行的文字颜色(选中行整行紫,其余常态)。
            只改文案颜色、不改行高,故不会像早期"重画全部行"那样与滚动打架;
            重画后由调用方再 _slash_scroll_into_view 兜一次滚动。"""
            try:
                ol = self.query_one("#slashlist", OptionList)
            except Exception:
                return
            items = getattr(self, "_slash_items", [])
            hl = ol.highlighted
            for i, item in enumerate(items):
                try:
                    ol.replace_option_prompt_at_index(i, self._slash_item_text(item, i == hl))
                except Exception:
                    pass

        def _slash_size_list(self, ol):
            """给 OptionList 一个**固定行高**(不超过 8 行):显式 height 覆盖 CSS 的 auto,
            让它确定成为滚动容器(否则真终端里它撑成全高、被面板裁掉 → 滚动条/scroll_y 都不生效)。
            行数少时按实际行数(不留空)。"""
            try:
                n = ol.option_count
                h = max(1, min(n, 8))
                ol.styles.height = h
                ol.styles.max_height = 8
            except Exception:
                pass

        def _slash_set_hl(self, new):
            """把选中游标设到某行,并**手动保证它滚进视窗**。
            实测:真终端里 OptionList 的 scroll_to_highlight() 不生效(highlighted 变了但视图不滚,
            选中项掉到可见区外);headless run_test 里却会滚 —— 这种"headless 绿、真终端坏"的坑
            必须信真终端。这里直接按 _index_to_line/_heights 算并设 scroll_y,不依赖内部滚动。"""
            try:
                ol = self.query_one("#slashlist", OptionList)
                n = ol.option_count
                if n <= 0:
                    return
                new = max(0, min(n - 1, new))
                ol.highlighted = new
                try:
                    ol.scroll_to_highlight()
                except Exception:
                    pass
                self._slash_colorize()              # 选中行整行变紫
                self._slash_scroll_into_view(ol, new)
            except Exception:
                pass

        def _slash_scroll_into_view(self, ol, idx):
            """确保 idx 这一项落在 OptionList 可视区内(手工算 y,直接设 scroll_y)。"""
            try:
                ol._update_lines()
                y = ol._index_to_line.get(idx, idx)
                h = ol._heights.get(idx, 1)
                view = ol.scrollable_content_region.height or 1
                cur = int(ol.scroll_y or 0)
                if y < cur:
                    ol.scroll_y = y
                elif y + h > cur + view:
                    ol.scroll_y = max(0, y + h - view)
            except Exception:
                pass

        def _slash_refresh(self, text):
            """按输入框文本刷新**一级**命令菜单。**仅**当单行、以 / 开头、且还没打空格时才显示;
            一旦有空格/换行,视为转入正文或参数,收起(避免 /usr/bin、8/9、a b 被误弹)。"""
            try:
                panel = self.query_one("#slashpanel")
                ol = self.query_one("#slashlist", OptionList)
            except Exception:
                return
            show = (text is not None and "\n" not in text
                    and text.startswith("/") and " " not in text)
            if not show:
                self._slash_close()
                return
            from wchat_py.cmdline import SLASH_COMMANDS
            prefix = text[1:].lower()
            entries = [e for e in SLASH_COMMANDS if e[0][1:].lower().startswith(prefix)]
            if not entries:
                self._slash_close()
                return
            self._slash_level = 1
            self._slash_second = None
            self._slash_items = entries
            self._slash_open = True
            # 命令名补到统一宽度 → 描述列对齐(像 claude code 两列)
            self._slash_namew = max([len(e[0]) for e in entries] or [0])
            ol.clear_options()
            for item in entries:
                ol.add_option(Option(self._slash_item_text(item), id=item[0]))
            panel.add_class("open")
            self._slash_size_list(ol)
            self._slash_set_labels("", "输入以过滤 · ↑↓ 选择 · Enter/Tab 确认 · Esc 关闭 · 也可鼠标点选")
            self._slash_set_hl(0)

        def _slash_open_second(self, name, opts):
            """进入二级枚举菜单(Claude `Select model` 那种):列出该命令的固定选项。"""
            try:
                ol = self.query_one("#slashlist", OptionList)
            except Exception:
                return
            self._slash_level = 2
            self._slash_second = {"name": name, "opts": opts}
            self._slash_items = list(opts)
            self._slash_open = True
            self._slash_namew = max([len(o[1]) for o in opts] or [0])
            ol.clear_options()
            for item in self._slash_items:
                ol.add_option(Option(self._slash_item_text(item), id=item[0]))
            self._slash_size_list(ol)
            try:
                from wchat_py.cmdline import SLASH_COMMANDS
                _desc = next((e[1] for e in SLASH_COMMANDS if e[0] == name), "")
                self._slash_set_labels("选择:%s   %s" % (name, _desc),
                                       "↑↓ 选择 · Enter/Tab 应用 · Esc 返回 · 也可鼠标点选")
            except Exception:
                pass
            self._slash_set_hl(0)

        def _slash_close(self):
            self._slash_open = False
            self._slash_level = 1
            self._slash_items = []
            self._slash_second = None
            try:
                self.query_one("#slashpanel").remove_class("open")
                self.query_one("#slashlist", OptionList).clear_options()
            except Exception:
                pass

        def _slash_back(self):
            """Esc:二级 → 回到一级(按当前输入文本重刷);一级 → 关闭。"""
            if getattr(self, "_slash_level", 1) == 2:
                try:
                    t = self.query_one("#input", ChatInput).text
                except Exception:
                    t = ""
                self._slash_level = 1
                self._slash_second = None
                self._slash_refresh(t)
            else:
                self._slash_close()

        def _slash_move(self, delta):
            if not getattr(self, "_slash_open", False):
                return
            try:
                ol = self.query_one("#slashlist", OptionList)
                n = ol.option_count
                if n <= 0:
                    return
                cur = ol.highlighted if ol.highlighted is not None else 0
                self._slash_set_hl((cur + delta) % n)      # 环形;原生 watch 自带滚动跟随
            except Exception:
                pass

        def _slash_accept_at(self, idx):
            """按索引触发当前层级的选中动作;返回是否处理了。"""
            if getattr(self, "_slash_level", 1) == 2:
                return self._slash_accept_second(idx)
            items = getattr(self, "_slash_items", [])
            if idx is None or not (0 <= idx < len(items)):
                return False
            name, _desc, kind, opts = items[idx]
            try:
                inp = self.query_one("#input", ChatInput)
            except Exception:
                inp = None
            if kind == "file":
                # /img:清空输入框 → 弹原生选择器 → 插入图片占位(不自动发送;用户可继续写问题)
                self._slash_close()
                if inp is not None:
                    try:
                        inp.text = ""
                        inp.cursor_location = (0, 0)
                    except Exception:
                        pass
                    try:
                        inp.action_pick_file()
                    except Exception:
                        pass
                    try:
                        inp.focus()
                    except Exception:
                        pass
                return True
            if kind == "pick":
                # 底部状态行两块的键盘等价物:关掉 / 菜单、清空输入,弹同一套选择弹窗。
                self._slash_close()
                if inp is not None:
                    try:
                        inp.text = ""
                        inp.cursor_location = (0, 0)
                    except Exception:
                        pass
                if name == "/stg":
                    self._open_foot_vendor()
                else:
                    self._open_foot_model()
                return True
            if kind == "enum":
                # 带固定选项 → 进二级菜单(选中后自动执行)
                self._slash_open_second(name, opts or [])
                return True
            # run:清空输入框后把命令交给统一入口
            self._slash_close()
            if inp is not None:
                try:
                    inp.text = ""
                    inp.cursor_location = (0, 0)
                except Exception:
                    pass
            self._handle_line_text(name)
            return True

        def _slash_accept(self):
            """选中当前高亮项;返回是否真的处理了(Enter/Tab 守卫据此决定是否吞掉)。"""
            if not getattr(self, "_slash_open", False):
                return False
            try:
                idx = self.query_one("#slashlist", OptionList).highlighted
            except Exception:
                idx = 0
            return self._slash_accept_at(idx)

        def _slash_accept_second(self, idx):
            sec = getattr(self, "_slash_second", None) or {}
            opts = sec.get("opts") or []
            name = sec.get("name") or ""
            if idx is None or not (0 <= idx < len(opts)) or not name:
                return False
            val = opts[idx][0]
            try:
                inp = self.query_one("#input", ChatInput)
            except Exception:
                inp = None
            self._slash_close()
            if inp is not None:
                try:
                    inp.text = ""
                    inp.cursor_location = (0, 0)
                except Exception:
                    pass
            self._handle_line_text("%s=%s" % (name, val))   # 选中即执行(自动发送)
            return True

        def on_option_list_option_highlighted(self, event):
            """鼠标悬停(或程序设 highlighted)使高亮变化 → 重着色,让悬停项也整行变紫。
            键盘路径已在 _slash_set_hl 同步着色;这里兜鼠标悬停。幂等,不会自激。"""
            try:
                if event.option_list is not self.query_one("#slashlist", OptionList):
                    return
            except Exception:
                return
            if getattr(self, "_slash_open", False):
                self._slash_colorize()

        def on_option_list_option_selected(self, event):
            """单击某个选项 → 选中并执行(与键盘 Enter 同一套 _slash_accept_at)。"""
            try:
                if event.option_list is not self.query_one("#slashlist", OptionList):
                    return
            except Exception:
                return
            if not getattr(self, "_slash_open", False):
                return
            self._slash_accept_at(event.option_index)

        def on_text_area_changed(self, event):
            """输入框内容变化 → 同步缩略图栏 + 刷新 `/` 菜单。只有主输入框(#input)才触发。"""
            try:
                ta = event.text_area
            except Exception:
                ta = None
            if ta is None or getattr(ta, "id", None) != "input":
                return
            try:
                inp = self.query_one("#input", ChatInput)
                inp._sync_img_tokens_after_change()
                self._sync_attachments_from_text(inp.text)
            except Exception:
                try:
                    self._sync_attachments_from_text(ta.text)
                except Exception:
                    pass
            # 二级菜单期间不因文本事件把用户踢回一级(用户应在选项间导航);只有文本被清空才收起。
            if getattr(self, "_slash_level", 1) == 2:
                if not (ta.text or "").strip():
                    self._slash_close()
                return
            self._slash_refresh(ta.text)

        # ---- 内容区(消息列表:每段一个 Static,顺序 append,自然从提问下一行开始) ----
        def _content(self):
            return self.query_one("#content", VerticalScroll)

        def _scroll_end(self):
            """无条件滚到内容区最底部。"""
            try:
                self._content().scroll_end(animate=False)
            except Exception:
                pass

        def _content_at_bottom(self):
            """内容区当前是否贴底(无溢出也视为贴底);用于决定新内容是否跟随滚动。"""
            try:
                c = self._content()
                if c.max_scroll_y <= 0:
                    return True
                return int(c.scroll_y) >= int(c.max_scroll_y) - 1
            except Exception:
                return True

        def _follow_scroll_end(self):
            """新内容挂载/刷新后,**等布局更新完**再贴底(调用前必须已判定原来在底部)。"""
            try:
                self.call_after_refresh(self._scroll_end)
            except Exception:
                self._scroll_end()

        def _mount(self, renderable, classes="", sep=True, force_scroll=False, follow=None):
            """挂一个消息 widget 到内容区。
            `sep=True`(默认):这是一个**逻辑块起点** → 若已有内容,加 `.blk`(margin-top:1)空一行。
            `sep=False`:工具块的续行(框线 `│`/状态 `└─`)→ 不加间距,紧跟上一个块。
            滚动:默认**仅在原本贴底时**跟随(用户上滚看旧内容时不强制拉回);
            `force_scroll=True` 用于用户显式动作(发消息/回显);`follow` 可显式指定是否跟随。"""
            w = None
            try:
                do_follow = bool(force_scroll) or (
                    self._content_at_bottom() if follow is None else bool(follow))
                cls = classes or ""
                if sep and getattr(self, "_has_blocks", False):
                    cls = (cls + " blk").strip()
                self._set_welcome(False)          # 有内容了 → 收起空态欢迎、亮出 #content
                w = Static(renderable, classes=cls) if cls else Static(renderable)
                self._content().mount(w)
                if sep:
                    self._has_blocks = True
                if do_follow:
                    self._follow_scroll_end()
            except Exception:
                pass
            return w

        def _mount_markdown(self, md_text, sep=True, force_scroll=False, follow=None):
            """把助手正文挂成一个**可选/可复制**的 markdown 块(见 _MarkdownStatic)。
            与 _mount 同样的 `.blk` 块间距规则;正文按控件宽度预渲成带样式 Text→Content,
            从而带 offset 元数据、可被原生拖拽选中复制。滚动规则同 `_mount`。"""
            try:
                do_follow = bool(force_scroll) or (
                    self._content_at_bottom() if follow is None else bool(follow))
                cls = "blk" if (sep and getattr(self, "_has_blocks", False)) else ""
                self._set_welcome(False)          # 有正文了 → 收起空态欢迎、亮出 #content
                w = _MarkdownStatic(md_text, classes=cls) if cls else _MarkdownStatic(md_text)
                self._content().mount(w)
                if sep:
                    self._has_blocks = True
                if do_follow:
                    self._follow_scroll_end()
            except Exception:
                pass

        def _ensure_live(self):
            if self._live_widget is None:
                cls = "blk" if self._has_blocks else ""
                self._set_welcome(False)          # 开始流式 → 收起空态欢迎、亮出 #content
                w = Static("", classes=cls)
                follow = self._content_at_bottom()
                try:
                    self._content().mount(w)
                    if follow:
                        self._follow_scroll_end()
                except Exception:
                    pass
                self._live_widget = w
                self._has_blocks = True

        def _simplest_on(self):
            try:
                from wchat_py.simplest import enabled
                return enabled()
            except Exception:
                return False

        def _simplest_status_text(self, phase, remaining=None):
            """状态行文本:走马灯点(1→2→3 循环)+ 文字颜色滑动渐变(蓝→紫→蓝)。

            phase 每帧 +1:既驱动结尾点循环(内部 %3),又驱动渐变相位(整串颜色随之流动)。
            `remaining` 非 None 时显示"倒计时 x 秒"(耗时 shell 执行中);否则显示"正在处理中"。
            颜色是逐字符 style,plain 文本不变(不影响任何按 plain 取字的断言)。
            """
            from wchat_py.simplest import working_text, countdown_text
            s = countdown_text(remaining, phase) if remaining is not None else working_text(phase)
            A = (120, 160, 255)          # 柔蓝
            B = (232, 140, 255)          # 柔紫
            period = 10.0                # 一串里约 10 个字符走完一个 A→B→A 的往返
            t = Text()
            for i, ch in enumerate(s):
                frac = ((i + phase) % period) / period
                wv = 1 - abs(2 * frac - 1)          # 三角波 0→1→0
                r = int(A[0] + (B[0] - A[0]) * wv)
                g = int(A[1] + (B[1] - A[1]) * wv)
                b = int(A[2] + (B[2] - A[2]) * wv)
                t.append(ch, style="italic #%02x%02x%02x" % (r, g, b))
            return t

        def _simplest_show_waiting(self):
            """挂一条「正在处理中,请稍后.」状态行(带跑马灯点 + 颜色渐变),并起定时器让它动。

            每进入一个"等待下一段正文"的阶段调用一次(turn 开始、每次正文段结束之后)。
            """
            try:
                self._simplest_stop_timer()
                self._cd_active = False          # 新一段等待不继承上一段的倒计时
                cls = "blk" if getattr(self, "_has_blocks", False) else ""
                self._set_welcome(False)
                txt = self._simplest_status_text(0)
                cls = (cls + " activity").strip()
                w = ActivityBlock(txt, classes=cls)
                follow = self._content_at_bottom()
                self._content().mount(w)
                self._simplest_status = w
                self._last_simplest_block = w
                self._simplest_phase = 0
                self._has_blocks = True
                if follow:
                    self._follow_scroll_end()
                # 0.4s 一帧 → 点从 1 增到 3 再回到 1(约 1.2s 一轮)+ 颜色随相位流动。
                self._simplest_timer = self.set_interval(0.4, self._simplest_tick)
            except Exception:
                pass

        def _simplest_begin(self):
            """-simplest:本轮开始挂一条等待状态行。"""
            if not self._simplest_on():
                return
            self._simplest_show_waiting()

        def _simplest_flip_done(self, interrupted=False):
            """把当前「正在处理中」状态行改成「处理完成」/「任务中断」并停动画。
            正文一开始调用时 interrupted=False;Ctrl+C 打断收尾时 interrupted=True
            (若当前等待块已被正文翻成完成,则回退到最后一个活动块改标题)。"""
            w = getattr(self, "_simplest_status", None)
            self._simplest_status = None
            self._simplest_stop_timer()
            if w is None and interrupted:
                w = getattr(self, "_last_simplest_block", None)
            targets = []
            if w is not None:
                targets.append(w)
            if interrupted:
                _tg = getattr(self, "_abort_target_block", None)
                if _tg is not None and _tg not in targets:
                    targets.append(_tg)
            if not targets:
                return
            try:
                from wchat_py.simplest import DONE, INTERRUPTED
                for _w in targets:
                    if interrupted:
                        try:
                            _w.mark_interrupted()
                        except Exception:
                            _w.mark_done()
                    else:
                        _w.mark_done()
                    _w.set_header(Text(INTERRUPTED if interrupted else DONE,
                                       style="italic " + _pal["faint"]))
            except Exception:
                pass

        def _simplest_segment_end(self):
            """工具轮边界(该段正文已输出完):定稿当前正文块,再在下方起一条新的等待状态行。

            幂等:若当前已在等待(_simplest_status 非空,即这段还没出正文),不做任何事,
            避免一轮里多次工具调用/多行 stdout 反复打断。只有"正文已出来(status 已被翻成
            处理完成)"且确有正文时,才收尾并开新段。
            """
            if not self._simplest_on():
                return
            if getattr(self, "_simplest_status", None) is not None:
                return
            if not (self._answer or "").strip() and not (self._reason or "").strip():
                return
            # 正文可能还没物化成 live widget(极快的连续事件在同一 tick 内到达)→ 先物化再定稿,
            # 否则 _finalize_live 见 _live_widget 为 None 会直接返回,这段正文就丢了。
            if self._live_widget is None:
                self._ensure_live()
                try:
                    self._live_widget.update(self._live_display())
                except Exception:
                    pass
            self._finalize_live()
            self._simplest_show_waiting()

        def _simplest_capture_thought(self, s):
            """极简模式：思考增量不显示在正文，但存入当前活动块，展开时可看。"""
            if not s:
                return
            w = getattr(self, "_simplest_status", None)
            if w is not None:
                try:
                    w.add_thought(s)
                except Exception:
                    pass

        def _simplest_capture_log(self, s):
            """极简模式：stdout 写入(工具横幅/状态摘要)存入当前活动块。

            先走 `_simplest_segment_end()` 保住"正文已出 → 工具轮新段"的边界：
            若当前正文刚定稿，新等待块会在此创建，本条写入归入新块。
            """
            if not s:
                return
            self._simplest_segment_end()
            if getattr(self, "_simplest_status", None) is None:
                # 防御：空正文 stream 等极端顺序下先把块建出来，别把日志丢在无主处。
                self._simplest_show_waiting()
            w = getattr(self, "_simplest_status", None)
            if w is not None:
                try:
                    w.add_log(s)
                except Exception:
                    pass

        def _simplest_flush(self):
            """一轮 drain 结束：把展开态积压的明细统一刷新一次(不每增量重排)。

            展开的实时块长高时,若外层内容区原本贴底,也保持贴底(不抢用户上滚)。
            """
            w = getattr(self, "_simplest_status", None)
            if w is None:
                return
            outer_bottom = self._content_at_bottom()
            try:
                changed = w.flush_refresh()
            except Exception:
                changed = False
            if changed and getattr(w, "_expanded", False) and outer_bottom:
                self._follow_scroll_end()

        def _simplest_shell_start(self, total):
            """前台 shell 开始执行:记住起始时刻与限时(秒),到点后由 tick 切换成倒计时。

            只在**跑起来且超过 _CD_THRESHOLD 秒仍未结束**时才真的显示倒计时 —— 快速命令
            根本不会亮,避免"倒计时600闪一下"。
            """
            try:
                self._cd_active = True
                self._cd_start = __import__("time").monotonic()
                self._cd_total = float(total or 0)
            except Exception:
                pass

        def _simplest_shell_end(self):
            """前台 shell 结束(未到/已到限时):撤掉倒计时,状态行回到覆盖前的样子(正在处理中)。"""
            self._cd_active = False

        def _simplest_tick(self):
            """定时器回调(UI 线程):相位 +1,推进跑马灯点与颜色渐变;耗时 shell 期间显示倒计时。"""
            w = getattr(self, "_simplest_status", None)
            if w is None:
                self._simplest_stop_timer()
                return
            try:
                self._simplest_phase = getattr(self, "_simplest_phase", 0) + 1
                _rem = None
                if getattr(self, "_cd_active", False):
                    import time as _t
                    _el = _t.monotonic() - getattr(self, "_cd_start", 0.0)
                    if _el >= _CD_THRESHOLD:            # 跑超过 ~3s 才亮倒计时
                        import math as _math
                        _rem = max(0, _math.ceil(getattr(self, "_cd_total", 0.0) - _el))
                w.set_header(self._simplest_status_text(self._simplest_phase, _rem))
            except Exception:
                pass

        def _simplest_stop_timer(self):
            t = getattr(self, "_simplest_timer", None)
            self._simplest_timer = None
            if t is not None:
                try:
                    t.stop()
                except Exception:
                    pass

        def _simplest_done(self, aborted=False):
            """-simplest:本轮结束,把仍在等待的状态行收成「处理完成」或「任务中断」。"""
            self._simplest_flip_done(interrupted=bool(aborted))
            self._abort_target_block = None

        def _reflow_activity_blocks(self):
            """宽度变化后同步 term_cols 并重排已展开的活动块(避免按旧宽截断/折行)。"""
            try:
                from wchat_py.render import set_term_cols as _stc
                w = self._content().size.width
                if w:
                    _stc(w)
                for blk in self.query(".activity"):
                    if getattr(blk, "_expanded", False):
                        try:
                            blk._refresh()
                        except Exception:
                            pass
            except Exception:
                pass

        def on_resize(self, event):
            """终端尺寸变化后按新宽度重算底栏与已展开活动块;挂载前静默跳过。"""
            try:
                self.call_after_refresh(self._foot_refresh)
            except Exception:
                pass
            try:
                self.call_after_refresh(self._reflow_activity_blocks)
            except Exception:
                pass

        def _sync_active_pane(self):
            """给当前聚焦的 pane 打 .active 类(目录/预览/内容),用于标题提亮 +
            活动窗格视觉提示(滚动条统一保持中性灰,不再用紫色大柱抢眼)。
            Textual 的 :focus-within 对祖先样式不一定即时重算,故由焦点事件显式同步
            (状态栏/输入框仍走 :focus-within)。"""
            try:
                cur = getattr(self, "focused", None)
                ids = set()
                while cur is not None:
                    wid = getattr(cur, "id", None)
                    if wid:
                        ids.add(wid)
                    cur = getattr(cur, "parent", None)
                for pane_id, active_ids in (
                    ("#dirbar", ("dirtree", "dirtitle")),
                    ("#filepreview", ("fpbody", "fpsearch_input", "fptitle", "fpclose")),
                    ("#contentbox", ("content", "welcome")),
                ):
                    try:
                        self.query_one(pane_id).set_class(
                            any(i in ids for i in active_ids), "active")
                    except Exception:
                        pass
            except Exception:
                pass

        def on_descendant_focus(self, event):
            self._sync_active_pane()

        def on_descendant_blur(self, event):
            self._sync_active_pane()

        def on_mount(self):
            if banner:
                self._mount(Text.from_ansi(banner))
            # 首次进入:内容区为空(无 banner/无历史)时显示居中欢迎提示;有 banner 则收着。
            self._set_welcome(not self._has_blocks)
            # 统一 markdown 观感:给 app 控制台压入与 mdrender 同一份现代主题。
            # Textual 的 RichVisual 渲染 mounted 的 rich.markdown.Markdown 时用的就是
            # app.console,所以这里 push 之后,TUI 里的标题/代码/链接/表格等样式与
            # 非 TUI 的 render_markdown 完全一致(以前 TUI 用的是 rich 纯默认:标题居中、
            # 品红/青色、粗体黑底代码块)。
            try:
                self.console.push_theme(markdown_theme(light=(_theme_mode == "light")))
            except Exception:
                pass
            self.query_one("#input", ChatInput).focus()
            self._refresh_workdir()   # 初始化输入框上方的工作目录栏(挂载后按真实宽度渲染)
            self._foot_reload_vendor()  # 底部状态行:厂商名要读配置文件(只在此/每轮结束时读)
            self._foot_refresh()
            self._sync_panes()        # 初始化三栏布局(目录默认收起 → 显示窄条;预览默认隐藏)
            self.set_interval(0.04, self._drain)
            # 本会话后台进程栏:定时轮询台账(收割已退进程 + 到点补 SIGKILL),
            # 有变化才重绘。首次立即刷一次。
            try:
                self._bg_refresh()
                self._bg_timer = self.set_interval(0.25, self._bg_refresh)
            except Exception:
                self._bg_timer = None
            # 边改边看:每 2 秒轮询 git,有改动才刷新(目录树标色 + 当前预览 diff)。
            # 节流避免频繁起 git 子进程;git 非仓库/无变化时开销极小。
            try:
                self._git_poll_timer = self.set_interval(2.0, self._git_poll_tick)
            except Exception:
                self._git_poll_timer = None
            # TUI 把一轮 turn 放 worker 线程跑,而 signal handler 只能在**主线程**装
            # (pty_run/install_signal_cleanup 在 worker 里装会被跳过)。这里(on_mount 是主线程)
            # 先把"被 kill/SIGHUP 时收掉前台 shell 进程组 + MCP daemon"的清理装上,否则 shell 工具
            # 在 worker 里装不上 → wchat 被杀时前台命令变孤儿。幂等,失败不影响启动。
            try:
                from wchat_py.termpty import install_signal_cleanup
                try:
                    from wchat_py import mcp_boot as _mbc
                    install_signal_cleanup(extra=_mbc._atexit_stop)
                except Exception:
                    install_signal_cleanup()
            except Exception:
                pass
            try:
                from wchat_py import render as _render
                _render.set_confirm_hook(self._confirm_blocking)
                _render.set_line_hook(self._line_blocking)
                _render.set_history_hook(self._render_loaded_history)
            except Exception:
                pass
            # `wchat "内容"`:进入后自动把这句话作为第一轮发出去(旧 plain/PTK 交互曾用
            # WCHAT_FIRST_TURN 消费;TUI 以前漏了这条,导致内容被静默丢弃 —— 现补上)。
            if first_turn:
                self.set_timer(0.05, lambda: self._inject_initial(first_turn))

        def _inject_initial(self, text):
            """把预置首轮当作一次用户提交(text 分支:回显 + 起一轮)。"""
            text = (text or "").strip()
            if not text or getattr(self, "_busy", False):
                return
            self._bg_auto_notify_count = 0
            self._mount_user_echo(text, history=True, force_scroll=True)
            self._busy = True
            self._simplest_begin()
            self._run_turn(text)

        def _confirm_blocking(self, title, mark, question):
            if threading.current_thread() is threading.main_thread():
                return False
            ev = threading.Event()
            box = {}

            def _show():
                def _done(result):
                    box["r"] = bool(result)
                    ev.set()
                try:
                    self.push_screen(ConfirmModal(title, mark, question), _done)
                except Exception:
                    box["r"] = False
                    ev.set()

            self.call_from_thread(_show)
            ev.wait()
            return box.get("r", False)

        def _line_blocking(self, question="", choices=None):
            """被 worker 线程(read_line)调用:弹输入框收一行文本,阻塞等结果。
            给了 choices 时弹**分页列表选择框**(HistoryPickModal),否则普通单行输入框。
            返回值:str = 用户提交的内容(可能空串);None = 用户按 Esc 取消(不能和空串混为一谈,
            否则 -l 取消会被当成"回车=第 1 条")。"""
            if threading.current_thread() is threading.main_thread():
                return None
            ev = threading.Event()
            box = {}

            def _done(result):
                # None(取消)原样保留,空串(回车提交空)也是空串 —— 两者语义不同,别在这一层抹平。
                box["r"] = result
                ev.set()

            def _show():
                try:
                    if choices:
                        self.push_screen(HistoryPickModal(question or "", choices), _done)
                    else:
                        self.push_screen(InputModal(question or ""), _done)
                except Exception:
                    box["r"] = None
                    ev.set()

            self.call_from_thread(_show)
            ev.wait()
            return box.get("r")

        def _user_echo_text(self, text):
            """用户输入回显:紫色 ❯ 前缀 + 主文字亮度正文(非反白、不整段加粗)。"""
            t = Text()
            t.append("❯ ", style="bold " + _pal["accent"])
            t.append(str(text or ""), style=_pal["text_primary"])
            return t

        def _render_loaded_history(self, msgs, header=""):
            """history hook(worker 线程):把加载的历史交给主线程**原生逐条渲染**。"""
            try:
                self.call_from_thread(self._mount_history, msgs, header)
            except Exception:
                pass

        def _mount_history(self, msgs, header=""):
            """主线程:清空内容区后,把历史**逐条**挂成消息 widget(只保留对话内容)。

            历史回看不展示工具调用/工具结果/思考/空 assistant 占位;后台自动通知
            压成一行灰字系统提示。过滤先于 HIST_MAX 截断,避免工具消息把真正问答挤掉。
            """
            try:
                for c in list(self._content().children):
                    c.remove()
            except Exception:
                pass
            self._has_blocks = False
            self._set_welcome(False)          # 准备挂历史 → 亮出 #content;挂完再按是否为空决定欢迎
            if header:
                # 抬头可能带多行:首行是"切换到…",其余是 `ℹ …` 信息提示(例如"该历史产生于 X,
                # 当前模型 Y,模型配置不随历史切换")。首行粗体、其余暗色,别让提示抢了正文的视觉。
                _hlines = header.split("\n")
                self._mount(Text(_hlines[0], style="bold"))
                for _hl in _hlines[1:]:
                    if _hl.strip():
                        self._mount(Text(_hl, style=_pal["faint"]))
            from wchat_py import repl as _repl
            items = _repl.history_visible_items(msgs)
            folded = max(0, len(items) - self.HIST_MAX)
            if folded:
                self._mount(Text("…（更早的 %d 条消息已折叠，可用 -msgs 查看全部）" % folded,
                                 style=_pal["faint"]))
            for kind, _role, content, _m in items[-self.HIST_MAX:]:
                if kind == "bg_notify":
                    self._mount(Text(_repl.bg_notify_summary(content), style=_pal["faint"]))
                elif kind == "user":
                    self._mount_user_echo(content, history=True)
                else:   # assistant
                    try:
                        self._mount_markdown(content)
                    except Exception:
                        self._mount(Text(content))
            self._scroll_end()
            self._set_welcome(not self._has_blocks)   # 历史为空 → 回到欢迎;有内容则收着

        def emit(self, s):
            self._q.put(("log", str(s), None))

        def stream(self, s):
            self._q.put(("live", str(s), False))

        def reason(self, s):
            # -simplest 下也不丢弃：进队列后由 _drain 收进活动块(折叠时不渲染)。
            self._q.put(("live", str(s), True))

        def _live_display(self):
            """流式 live 区的显示文本。**思考与正文之间换一行**:用户实测思考末尾紧贴正文很别扭,
            希望思考结束后正文另起一行(仅流式期;md 定稿阶段 reason/answer 是两个独立 widget,本就分行)。"""
            t = Text()
            if self._reason:
                t.append(self._reason, style=_pal["faint"])
            if self._answer:
                # 思考非空且正文开始:确保正文另起一行(思考没以换行结尾就补一个,不重复补)。
                if self._reason and not self._reason.endswith("\n"):
                    t.append("\n")
                t.append(self._answer)
            return t

        def _hint_text(self, t):
            """把带 dim│ 前缀的"提示行"转成 TUI 展示:去掉每行行首的竖线前缀,整行统一成
            "思考内容灰 + 斜体"(dim italic,与 placeholder/状态行同档次要文本样式)。
            保留行内其它 ANSI(如 ✅/⚠ 的颜色)——只把**基础**色与字形统一,不动语义强调。"""
            lines = [_HINT_BAR_RE.sub("", ln, count=1) for ln in t.split("\n")]
            joined = "\n".join(lines)
            # 单色化状态 emoji:彩色 ✅/❌/⚠️ 在黑色/白色终端都过于抢眼,改成文本符号
            # (✓/✗/⚠),继承下面的 dim italic 灰色,不中断正文阅读节奏。
            for _a, _b in (("✅", "✓"), ("✔️", "✓"), ("✔", "✓"), ("☑️", "✓"),
                           ("❌", "✗"), ("⛔", "✗"), ("⚠️", "⚠")):
                joined = joined.replace(_a, _b)
            txt = Text.from_ansi(joined)
            txt.style = "italic " + _pal["faint"]
            return txt

        def _render_reason(self, text):
            """思考渲染(两档):
            · 默认(-tf=off):**折叠成一行**(▸ + 首个非空行、压空白);单行由 CSS
              (`.reason { text-wrap:nowrap; text-overflow:ellipsis }`)保证,超宽自动 … 截断。
            · -tf=on:**按原始分行忠实展示**。不再走 render_reason→render_markdown 那趟
              markdown 重排(它会把思考自带的换行当软换行合并成一段、还把每行补行尾空格到满宽
              → "整段重排 + 补空格 + 流式到定稿形态跳变")。这里只保留模型给的行结构(含内部
              空行),每行两格缩进、整块 dim;超宽由 `.reason-full { text-wrap: wrap }` 自然
              折行,内容一字不丢、也不补行尾空格。"""
            try:
                from wchat_py.render import think_full
                if think_full():
                    lines = (text or "").splitlines()
                    # 去掉首尾纯空行(避免块首/块尾多余空白),**内部空行保留**(段落结构)
                    while lines and not lines[0].strip():
                        lines.pop(0)
                    while lines and not lines[-1].strip():
                        lines.pop()
                    if not lines:
                        return Text("")
                    t = Text()
                    t.append("▸", style=_pal["faint"])
                    for ln in lines:
                        if ln.strip():
                            t.append("\n  " + ln, style=_pal["faint"])
                        else:
                            t.append("\n", style=_pal["faint"])   # 内部空行:不补缩进空格
                    return t
                first = ""
                for ln in (text or "").splitlines():
                    s = " ".join(ln.split())
                    if s:
                        first = s
                        break
                if not first:
                    return Text("")
                return Text("▸ " + first, style=_pal["faint"])
            except Exception:
                return Text(text or "", style=_pal["faint"])

        def _reason_classes(self):
            """reason 块要挂的 class:-tf=on 用 `reason reason-full`(可折行);
            默认只用 `reason`(nowrap+ellipsis,折叠单行)。"""
            try:
                from wchat_py.render import think_full
                return "reason reason-full" if think_full() else "reason"
            except Exception:
                return "reason"

        def _finalize_live(self):
            """定稿 live 缓冲:移除临时 widget;思考按折叠档、正文按 Markdown 各挂一段。"""
            if self._live_widget is None:
                return
            w, reason, answer = self._live_widget, self._reason, self._answer
            follow = self._content_at_bottom()   # 移除临时块会改布局,先记下用户是否在底部
            self._live_widget = None
            self._reason = ""
            self._answer = ""
            try:
                w.remove()
            except Exception:
                pass
            if reason.strip():
                self._mount(self._render_reason(reason), classes=self._reason_classes(),
                            follow=follow)
            if answer.strip():
                try:
                    self._mount_markdown(answer, follow=follow)
                except Exception:
                    self._mount(Text(answer), follow=follow)

        def _bg_notify_enabled(self):
            try:
                v = os.environ.get("WCHAT_BG_NOTIFY", "1")
                return str(v).strip().lower() not in ("0", "false", "no", "off")
            except Exception:
                return True

        def _bg_notify_limit(self):
            try:
                v = int(os.environ.get("WCHAT_BG_NOTIFY_MAX") or 3)
                return v if v > 0 else 3
            except (TypeError, ValueError):
                return 3

        def _maybe_bg_notify(self):
            """后台任务自然退出且模型空闲时,主动发起一轮模型对话告知状态。

            只取 `exited` 事件(用户点击 × 的 `user_stopped` 事件保留在队列里,由下次
            主请求的 with_events_note 消费);忙/有排队用户消息/有弹窗/达到连续轮数上限
            时不触发。合成 prompt 会作为一条系统生成 user 消息进入会话历史。
            """
            if not self._bg_notify_enabled():
                return False
            if getattr(self, "_busy", False):
                return False
            try:
                if not self._pending.empty():
                    return False
            except Exception:
                pass
            try:
                if len(getattr(self, "screen_stack", []) or []) > 1:
                    return False
            except Exception:
                pass
            if getattr(self, "_bg_auto_notify_count", 0) >= self._bg_notify_limit():
                return False
            try:
                from wchat_py import bgproc as _bgproc
                evs = _bgproc.drain_events(kinds=("exited",))
            except Exception:
                return False
            if not evs:
                return False
            prompt = _bgproc.format_completion_prompt(evs)
            if not prompt:
                return False
            self._bg_auto_notify_count = getattr(self, "_bg_auto_notify_count", 0) + 1
            short = "、".join("%s(PID %s)" % (e.get("id") or "?", int(e.get("pid") or 0))
                             for e in evs[:3])
            if len(evs) > 3:
                short += " 等 %d 个" % len(evs)
            try:
                self._mount(Text("（后台任务已结束，自动通知模型继续：%s）" % short,
                                 style=_pal["faint"]))
            except Exception:
                pass
            self._busy = True
            self._simplest_begin()
            self._run_turn(prompt)
            return True

        def _bg_refresh(self, force=False):
            """刷新输入框上方后台进程栏;空闲时处理后台任务完成自动通知。"""
            try:
                from wchat_py import bgproc as _bgproc
                procs = _bgproc.snapshot()
                try:
                    W = self.screen.size.width or 80
                except Exception:
                    W = 80
                sig = (W, tuple((p.get("id"), p.get("pid"), p.get("status"),
                                 p.get("command")) for p in procs))
                if force or sig != getattr(self, "_bg_last", None):
                    self._bg_last = sig
                    bar = self.query_one("#bgbar", BackgroundBar)
                    bar.set_rows(procs, W)
                    bar.set_class(bool(procs), "shown")
            except Exception:
                pass
            try:
                self._maybe_bg_notify()
            except Exception:
                pass

        def _refresh_status(self):
            """状态区=**当前 auto 档位标记**(输入框上方常驻)。auto 未开则清空。
            已自动放行次数会随工具放行变化,每 tick 重算,变了才重绘。"""
            try:
                from wchat_py.auto_enable import marker_text
                m = marker_text() if (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE")) else ""
            except Exception:
                m = ""
            if self._last_marker == m:
                return
            self._last_marker = m
            try:
                st = self.query_one("#status", Static)
                # marker_text() 自带 \033[2m(dim):dim 会把 CSS 灰再压暗一档(实测 #6a6a6a →
                # ~#4a4a4a),深色终端上几乎看不见。这里**剥掉 ANSI**、颜色/斜体交给 CSS
                # (#status.on = 与 placeholder 同一灰+斜体),让状态行清楚可读。
                plain = re.sub(r"\x1b\[[0-9;]*m", "", m).strip() if m else ""
                st.update(Text(plain) if plain else "")
                # 有标记才占高度(#status.on),否则 collapsed 成 0 —— 无 auto 时不留过宽空档
                st.set_class(bool(m), "on")
            except Exception:
                pass

        # ---- 底部状态行:厂商 / model / 思考 / 上下文用量 ----
        def _foot_reload_vendor(self):
            """重读配置文件里的当前厂商组(读盘,故**不**放进 0.04s tick)。
            调用点:on_mount、每轮结束(_on_turn_done)、切换厂商后。失败静默(不影响主流程)。"""
            try:
                from wchat_py import setup as _setup
                self._foot_vendor = _setup.active_group() or ""
            except Exception:
                self._foot_vendor = ""

        def _foot_styled(self, kind, txt):
            """底部状态行分色:标签(#6a6a6a)弱、值继承控件亮色(#a8a8a8 / hover 紫);
            下拉箭头 ▾ 固定 #808080。不改 plain 文案,既有宽度压缩与测试断言不受影响。"""
            from rich.text import Text as _T
            t = _T()
            label, rest = "", str(txt or "")
            prefixes = {
                "vendor": ("厂商: ",),
                "model": ("model: ",),
                "effort": ("effort: ", "eff: "),
                "token": ("token: ",),
                "think": ("think: ",),
            }.get(kind, ())
            for pre in prefixes:
                if pre and rest.startswith(pre):
                    label, rest = pre, rest[len(pre):]
                    break
            if label:
                t.append(label, style=_pal["faint"])
            if kind in ("vendor", "model", "effort", "think") and rest.endswith(" ▾"):
                t.append(rest[:-2])
                t.append(" ▾", style=_pal["muted"])
            elif rest:
                t.append(rest)
            return t

        def _foot_refresh(self):
            """按环境变量重画底部状态行(纯内存读,**可**每 tick 调)。
            只更新变化了的控件,避免每 0.04s 触发一次重绘。"""
            try:
                model = os.environ.get("WCHAT_MODEL") or os.environ.get("FLASH_MODEL") or ""
                think = "think: on" if (os.environ.get("WCHAT_THINKING") or "disabled") == "enabled" \
                    else "think: off"
                effort = (os.environ.get("WCHAT_REASONING_EFFORT") or "default").strip().lower() \
                    or "default"
                # token 从 token_info 取(真实 usage → 上次真值 → 字节粗算 的降级链);
                # 没传时退回只读环境变量(仅测试/独立跑 tui 的场景)。
                used, lim = 0, 0
                if self._token_info is not None:
                    try:
                        used, lim = self._token_info()
                    except Exception:
                        used, lim = 0, 0
                else:
                    try:
                        used = int(os.environ.get("WCHAT_LAST_PROMPT_TOKENS") or 0)
                    except (TypeError, ValueError):
                        used = 0
                    try:
                        lim = int(os.environ.get("TOKEN_THRESHOLD") or 0)
                    except (TypeError, ValueError):
                        lim = 0
                pct = int(used * 100 / lim) if lim > 0 else 0
                try:
                    W = self.screen.size.width
                except Exception:
                    W = 80
                # 先按完整文案估宽(含控件 padding / 最小间隔);放不下再统一缩写标签与
                # token(省掉「厂商:/model:/effort:/token:」前缀);仍放不下才截断 model 名。
                # 不能只靠固定列阈值:模型名长短差很多,而「effort: default ▾」把宽屏
                # 总宽又推高约 18 列,80~90 列下会和右侧 token 叠在一起(实测)。
                try:
                    from wchat_py.render import display_width as _dw, ellipsis as _ell
                except Exception:
                    _dw = lambda t: len(str(t or ""))
                    _ell = lambda t, n: str(t or "")[:max(0, int(n))]
                _vend = self._foot_vendor or "?"
                _model = model or "?"
                _vendor_full = "厂商: %s ▾" % _vend
                _vendor_short = "%s ▾" % _vend
                _model_full = "model: %s ▾" % _model
                _model_short = "%s ▾" % _model
                _effort_full = "effort: %s ▾" % effort
                _effort_short = "eff: %s ▾" % effort
                def _tok_n(n):
                    try:
                        n = int(n)
                    except Exception:
                        n = 0
                    if n >= 1000000:
                        return "%dM" % (n // 1000000)
                    if n >= 1000:
                        return "%dk" % (n // 1000)
                    return str(n)
                _tok_full = "token: %s/%s (%d%%)" % (_tok_n(used), _tok_n(lim), pct)
                _tok_short = "%s/%s (%d%%)" % (_tok_n(used), _tok_n(lim), pct)
                # 固定占位:footbar 左 padding 1 + 3 个 .footsep 各宽 3(=9);
                # token 由 dock:right 贴右,无需 spacer(少占 1 列,60 列也放得下 ▾)
                _fixed = 10
                _vendor_txt, _model_txt = _vendor_full, _model_full
                _effort_txt, _tok_txt = _effort_full, _tok_full

                def _row_w(v, m, e, t):
                    return _fixed + _dw(v) + _dw(m) + _dw(think) + _dw(e) + _dw(t)

                # 按"信息损失最小"逐级压缩:token 单位缩写 → 厂商前缀 → effort 前缀
                # → model 前缀 → 最后才截断 model 名。这样 90~100 列常能保住
                #「effort: default ▾」完整标签,只有更窄才退成「eff: default ▾」。
                if _row_w(_vendor_txt, _model_txt, _effort_txt, _tok_txt) > W:
                    _tok_txt = _tok_short
                if _row_w(_vendor_txt, _model_txt, _effort_txt, _tok_txt) > W:
                    _vendor_txt = _vendor_short
                if _row_w(_vendor_txt, _model_txt, _effort_txt, _tok_txt) > W:
                    _effort_txt = _effort_short
                if _row_w(_vendor_txt, _model_txt, _effort_txt, _tok_txt) > W:
                    _model_txt = _model_short
                if _row_w(_vendor_txt, _model_txt, _effort_txt, _tok_txt) > W:
                    _other = (_fixed + _dw(_vendor_txt) + _dw(think)
                              + _dw(_effort_txt) + _dw(_tok_txt))
                    _avail = int(W - _other)
                    if _avail >= 3:
                        _model_txt = _ell(_model, _avail - 2) + " ▾"
                    elif _avail == 2:
                        _model_txt = " ▾"
                    elif _avail == 1:
                        _model_txt = "…"
                    else:
                        _model_txt = ""
                sig = (_vendor_txt, _model_txt, think, _effort_txt, _tok_txt)
                if sig == self._foot_last:
                    return
                self._foot_last = sig
                self.query_one("#foot_vendor", Static).update(
                    self._foot_styled("vendor", _vendor_txt))
                self.query_one("#foot_model", Static).update(
                    self._foot_styled("model", _model_txt))
                self.query_one("#foot_think", Static).update(
                    self._foot_styled("think", think))
                self.query_one("#foot_effort", Static).update(
                    self._foot_styled("effort", _effort_txt))
                self.query_one("#foot_token", Static).update(
                    self._foot_styled("token", _tok_txt))
            except Exception:
                pass

        def _foot_busy_hint(self):
            self._mount(Text("(上一轮仍在进行,请稍候再切换)", style=_pal["faint"]), sep=False)
            self._focus_input_later()

        def _open_foot_vendor(self):
            """点底部「厂商」→ 列出 config 里所有 @model 组。忙时禁点(切换会串模型)。"""
            if getattr(self, "_busy", False):
                self._foot_busy_hint()
                return
            try:
                from wchat_py import setup as _setup
                groups = _setup.model_groups()
                cur = _setup.active_group()
            except Exception as e:
                self._mount(Text("⚠ 读取厂商列表失败: %s" % e, style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            if not groups:
                self._mount(Text("⚠ 配置里没有可用的厂商组(先跑 wchat -config)", style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            items = [(g, g, g == cur) for g in groups]
            try:
                self.push_screen(PickModal("切换厂商(会话上下文保留)", items),
                                 self._on_foot_vendor_pick)
            except Exception:
                self._focus_input_later()

        def _on_foot_vendor_pick(self, name):
            if not name:
                self._focus_input_later()
                return
            if name == (self._foot_vendor or ""):
                self._focus_input_later()
                return
            # 走元命令通道(worker 线程):与手敲命令**同一套**实现(_default_meta → model_group),
            # 这样 tui/非 tui 的切换语义不会各写一份而漂移。
            self._busy = True
            self._run_meta("model_group", name)

        def _open_foot_model(self):
            """点底部「model」→ flash / pro 两项。忙时禁点。"""
            if getattr(self, "_busy", False):
                self._foot_busy_hint()
                return
            flash = (os.environ.get("FLASH_MODEL") or "").strip()
            pro = (os.environ.get("PRO_MODEL") or flash).strip()
            cur = (os.environ.get("WCHAT_MODEL") or flash).strip()
            # 当前项的判定:模型名可能与 flash/pro 都相同(用户配置里常见),
            # 此时两个都给"当前"会让用户以为可以区分 —— 按实际 model 相等来标,但只标第一个
            # (flash 优先,因为切厂商/默认档都落到 flash)。
            items = [
                ("model_flash", "flash  — %s" % (flash or "?"), cur == flash),
                ("model_pro", "pro  — %s" % (pro or "?"), (cur == pro) and (cur != flash)),
            ]
            try:
                self.push_screen(PickModal("切换模型", items), self._on_foot_model_pick)
            except Exception:
                self._focus_input_later()

        def _on_foot_model_pick(self, act):
            if not act:
                self._focus_input_later()
                return
            # 同厂商切换:复用既有元命令(model_flash / model_pro),
            # 它们负责改 Session + 环境变量,这里只负责在 worker 里跑完再刷新底栏。
            self._busy = True
            self._run_meta(act, "")

        def _toggle_foot_think(self):
            """点底部「think: on/off」直接切换思考开关(与 model 菜单分开,避免层级混乱)。"""
            if getattr(self, "_busy", False):
                self._foot_busy_hint()
                return
            cur_on = (os.environ.get("WCHAT_THINKING") or "disabled") == "enabled"
            self._busy = True
            self._run_meta("thinking_off" if cur_on else "thinking_on", "")

        def _open_foot_effort(self):
            """点底部「effort: xxx ▾」→ default/low/medium/high/max 选择;忙时禁点。"""
            if getattr(self, "_busy", False):
                self._foot_busy_hint()
                return
            try:
                from wchat_py.session import EFFORT_CHOICES
            except Exception:
                EFFORT_CHOICES = ("default", "low", "medium", "high", "max")
            cur = (os.environ.get("WCHAT_REASONING_EFFORT") or "default").strip().lower() or "default"
            labels = {
                "default": "default  — 不发送 reasoning_effort(厂商默认)",
                "low": "low  — 低",
                "medium": "medium  — 中",
                "high": "high  — 高",
                "max": "max  — 最高",
            }
            items = [(v, labels.get(v, v), cur == v) for v in EFFORT_CHOICES]
            try:
                self.push_screen(PickModal("选择思考强度", items), self._on_foot_effort_pick)
            except Exception:
                self._focus_input_later()

        def _on_foot_effort_pick(self, act):
            if not act:
                self._focus_input_later()
                return
            self._busy = True
            self._run_meta("reasoning_effort", act)

        # ---- 输入区上边框工作目录标题:渲染 / 刷新 / 点击菜单 ----
        def _dir_title_text(self):
            """目录栏页签头(两行):第 1 行 `▾ 目录`,第 2 行当前根目录名(弱灰)。
            目录头与预览页签头统一为 2 行高、左对齐、同档灰;聚焦时由 CSS 提亮为紫色。"""
            root = getattr(self, "_workdir_full", "") or os.path.realpath(
                os.environ.get("WORK_ROOT") or os.getcwd())
            name = os.path.basename(root.rstrip(os.sep)) or root
            t = Text()
            t.append("▾ 目录", style="bold")
            t.append("\n")
            t.append(name, style=_pal["muted"])
            return t

        def _workdir_bar_text(self):
            """工作目录标题文本:`<路径>  ·  git:<分支>  ▾`;折叠态用 `~` 缩家目录。
            渲染在输入框上边框(border_title),整段统一灰色;非 git 仓库只显示路径;
            尾部 `▾` 提示点击标题/上边框可打开菜单。不用彩色 📁 emoji:路径本身
            已足够可辨,图标统一走单色几何字形,语言更克制。"""
            full = getattr(self, "_workdir_full", "") or os.path.realpath(
                os.environ.get("WORK_ROOT") or os.getcwd())
            disp = full if getattr(self, "_workdir_expanded", False) else _pretty_path(full)
            t = Text()
            # 路径主体:加粗 + 继承 border-title-color(暗/亮主题主级;hover 变强调紫)
            t.append(disp, style="bold")
            br = getattr(self, "_git_branch", "") or ""
            if br:
                # 分支/分隔符/箭头弱一档;点击整条标题仍由 InputFrame 统一反馈
                t.append("  ·  git:" + br, style=_pal["faint"])
            t.append("  ", style=_pal["faint"])
            t.append("▾", style=_pal["faint"])
            return t

        def _refresh_workdir(self, expand=None):
            """重算全路径并重绘工作目录栏;expand 非 None 时同步展开/折叠态。
            切换工作目录时同步重取 git 分支;仅展开态变化/分支轮询刷新时复用已有分支
            (git 轮询已把新分支写进 `_git_branch`,不在这里重复起子进程)。"""
            try:
                _old_full = getattr(self, "_workdir_full", "")
                self._workdir_full = os.path.realpath(
                    os.environ.get("WORK_ROOT") or os.getcwd())
                if self._workdir_full != _old_full or not hasattr(self, "_git_branch"):
                    self._git_branch = _collect_git_branch(self._workdir_full)
                if expand is not None:
                    self._workdir_expanded = bool(expand)
                frame = self.query_one("#inputrow")
                frame.border_title = self._workdir_bar_text()
                frame.set_class(self._workdir_expanded, "full")
                # 目录栏页签头的第二行(根目录名)跟随工作目录
                try:
                    self.query_one("#dirtitle", Static).update(self._dir_title_text())
                except Exception:
                    pass
                # 目录树跟随工作目录:重指根路径(Textual 的 watch_path 会自动重填)。
                try:
                    tree = self.query_one("#dirtree")
                    if str(tree.path) != self._workdir_full:
                        tree.path = self._workdir_full
                except Exception:
                    pass
            except Exception:
                pass

        def _set_workdir_expanded(self, flag):
            self._refresh_workdir(expand=flag)

        def _open_workdir_menu(self):
            """点击输入框上边框的工作目录标题:弹出小菜单(在文件管理器打开 / 更换工作目录)。"""
            full = getattr(self, "_workdir_full", "") or os.path.realpath(
                os.environ.get("WORK_ROOT") or os.getcwd())
            try:
                self.push_screen(
                    WorkdirMenuModal(full, _pretty_path(full)),
                    self._on_workdir_menu)
            except Exception:
                pass

        def _on_workdir_menu(self, action):
            """工作目录菜单回调:action = filemgr(文件管理器打开) / change(更换目录) / None(取消)。"""
            if not action:
                return
            full = getattr(self, "_workdir_full", "") or os.path.realpath(
                os.environ.get("WORK_ROOT") or os.getcwd())
            if action == "filemgr":
                ok, msg = _open_path_in_file_manager(full)
                if not ok:
                    self._mount(Text("▸ %s: %s" % (msg, full), style=_pal["faint"]), sep=False)
            elif action == "change":
                self._begin_switch_workdir("")
                return          # 切换流程自己会回焦输入框,不走下面统一回焦
            try:
                self.query_one("#input", ChatInput).focus()
            except Exception:
                pass

        def _auto_on(self):
            """当前是否处于 auto 档(AUTO_MODE/WCHAT_AUTO_MODE 任一有值)。"""
            return bool(os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE"))

        def _begin_switch_workdir(self, arg=""):
            """更换工作目录入口(工作目录栏菜单「更换工作目录…」与 `/cd` 共用)。
            规则:auto 下禁止(信任边界不可动态平移);忙时禁止;其余弹原生选目录
            (arg 显式给路径则跳过选择器,但仍过合法性校验)。"""
            if self._auto_on():
                self._mount(Text("⚡ auto 开启中,不能更换工作目录。请先 /noauto 关闭 auto,再换目录。",
                                 style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            if getattr(self, "_busy", False):
                self._mount(Text("(上一轮仍在进行,请稍候再换目录)", style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            arg = (arg or "").strip()
            if arg:
                target = arg
            else:
                try:
                    from wchat_py.repl import _pick_dir
                    target = _pick_dir(self._workdir_full)
                except Exception:
                    target = ""
                if not target or target == "CANCELLED":
                    self._focus_input_later()
                    return
            ok, res = _validate_workdir(target)
            if not ok:
                self._mount(Text("⚠ 无法切换工作目录: " + res, style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            self._do_switch_workdir(res)

        def _do_switch_workdir(self, real):
            """执行切换:chdir + 改 WORK_ROOT + (可选)重建会话 system + 刷新工作目录栏。
            不重启进程;不动审计/备份/回滚(auto 与切换互斥,非 auto 下这几项本就不生效)。
            保留当前对话(仅原地改 messages[0] 的 system,见 cli 侧回调)。"""
            try:
                os.chdir(real)
            except Exception as e:
                self._mount(Text("⚠ 切换失败(chdir): %r" % (e,), style=_pal["faint"]), sep=False)
                self._focus_input_later()
                return
            os.environ["WORK_ROOT"] = real
            cb = getattr(self, "_on_workdir_change", None)
            if cb is not None:
                try:
                    cb(real)          # cli 侧:按新根重建 system 提示(只改 messages[0],保留对话)
                except Exception:
                    pass
            self._refresh_workdir(expand=False)
            self._mount(Text("▸ 已切换工作目录: " + _pretty_path(real), style=_pal["faint"]), sep=False)
            self._focus_input_later()

        def _focus_input_later(self):
            try:
                self.query_one("#input", ChatInput).focus()
            except Exception:
                pass

        def _drain(self):
            # 全屏 TUI:把横幅/状态行的宽度算据覆盖成**内容区实际宽度**(否则按终端全宽算 → 折行)。
            try:
                from wchat_py.render import set_term_cols as _stc
                _w = self._content().size.width
                if _w:
                    _stc(_w)
            except Exception:
                pass
            changed = False
            try:
                while True:
                    ev = self._q.get_nowait()
                    if ev[0] == "shell_countdown_start":
                        self._simplest_shell_start(ev[1]); continue
                    if ev[0] == "shell_countdown_end":
                        self._simplest_shell_end(); continue
                    if ev[0] == "simplest_abort":
                        # Ctrl+C 打断说明:收进当前/最近活动块明细,不触发 segment 新开等待块
                        _at = str(ev[1] or "").strip()
                        if _at:
                            _wblk = (getattr(self, "_simplest_status", None)
                                     or getattr(self, "_last_simplest_block", None))
                            if _wblk is not None:
                                try:
                                    _wblk.add_log(_at)
                                except Exception:
                                    pass
                        continue
                    if ev[0] == "simplest_log":
                        # -simplest:工具横幅/状态摘要不直接显示,收进当前活动块(展开可看);
                        # 同一条事件仍承担"工具轮边界"语义(收尾正文段 + 起新等待块)。
                        self._simplest_capture_log(ev[1])
                        continue
                    if ev[0] == "live":
                        if ev[2]:
                            if self._simplest_on():
                                self._simplest_capture_thought(ev[1])
                            else:
                                self._reason += ev[1]
                                changed = True
                        else:
                            # -simplest:正文一开始就出现 → 把上头的「正在处理中」翻成「处理完成」。
                            if self._simplest_on() and getattr(self, "_simplest_status", None) is not None:
                                self._simplest_flip_done()
                            self._answer += ev[1]
                            changed = True
                    else:  # log:先定稿 live 再挂内容;auto 标记行只进状态区(不进内容区)
                        t = ev[1]
                        if "本次会话已自动放行" in t:
                            continue
                        # 每个 write 挂成一个 Static;去掉尾部换行(Static 带尾换行会多渲染一空行,
                        # 造成横幅与结果之间/块之间多出空行),纯空白写入直接丢弃(不挂空行)。
                        t = t.rstrip("\n")
                        # 去掉行尾的 **裸 \r**:toolrun 展开档按真终端习惯逐行写 `...\r\n`
                        # (终端里 \r 是回车,无妨;但 TUI 把每次 write 当一条 log,交给
                        # rich `Text.from_ansi` 渲染 —— venv 的 rich 15.0.0 对**结尾带 \r** 的串
                        # 直接返回空串,于是 `-tf=on` 的每一行 shell 输出都变成空白,整段框"没显示"。
                        # 命令真实输出里的 \r 早已被 termwin.clean_line 清掉,这里的 \r 只有行尾这一个,
                        # 去掉它不丢任何内容。\x1b[2K 之类的清行码 from_ansi 本就会静默忽略,无需处理。
                        t = t.replace("\r", "")
                        if not t.strip():
                            continue
                        self._finalize_live()
                        style = ev[2] if len(ev) > 2 else None
                        # 工具块的续行(框线 `│` / 状态 `└─`)**不**加块间空行;横幅(⏺)与其它=新块。
                        # _cont 用**原文**判定:提示行带 dim│ 时也归为续行、保持紧凑(不逐行空行)。
                        _cont = ("└─" in t) or ("│" in t)
                        if style is None and _HINT_BAR_RE.match(t):
                            # 提示行:去掉行首 dim│ 前缀,统一成"思考内容灰 + 斜体"(不再是竖线)。
                            hint = self._hint_text(t)
                            if not hint.plain.strip():
                                continue          # 去前缀后是空行(如 helptext 里的空行)→ 不挂
                            _hplain = hint.plain.replace("\n", " ").strip()
                            if _hplain.startswith("✓"):
                                # 连续 ✓ 确认类提示(切模型/思考强度/开关等)合并成可折叠摘要:
                                # 第 1 条原样显示;第 2 条起显示「最新一条 · 另 N 条」,点击展开。
                                try:
                                    _cw = self._content()
                                    _last = _cw.children[-1] if _cw.children else None
                                except Exception:
                                    _cw, _last = None, None
                                if self._hint_group is not None and _last is self._hint_group:
                                    self._hint_lines.append(_hplain)
                                    self._hint_group.set_lines(self._hint_lines)
                                    if self._content_at_bottom():
                                        self._follow_scroll_end()
                                    continue
                                self._hint_lines = [_hplain]
                                _hg = HintGroup(self._hint_lines, classes="hintgroup")
                                self._hint_group = _hg
                                try:
                                    _follow = self._content_at_bottom()
                                    self._set_welcome(False)
                                    self._content().mount(_hg)
                                    if _follow:
                                        self._follow_scroll_end()
                                except Exception:
                                    pass
                                continue
                            self._hint_group = None
                            self._hint_lines = []
                            self._mount(hint, sep=(not _cont))
                        else:
                            self._mount(Text(t, style=style) if style else Text.from_ansi(t),
                                        sep=(not _cont))
            except queue.Empty:
                pass
            if changed and (self._reason or self._answer):
                follow = self._content_at_bottom()
                self._ensure_live()
                try:
                    self._live_widget.update(self._live_display())
                except Exception:
                    pass
                if follow:
                    self._follow_scroll_end()
            if self._simplest_on():
                self._simplest_flush()
            self._refresh_status()
            self._foot_refresh()      # 底部状态行:token/模型/思考随 usage 与切换变化(纯内存读)

        def on_chat_input_submitted(self, event):
            self._handle_line_text(event.value or "")

        def _handle_line_text(self, text):
            """一行输入的统一入口:分类(元命令/正文)后分发。输入框提交与 `/` 菜单选中都走这里,
            保证两条路径**同一套**语义(不会菜单选中和手敲行为不一致)。"""
            if not text.strip():
                return
            # 用户有任何输入 = 新的一次用户交互:重置后台完成自动续轮的连续次数
            self._bg_auto_notify_count = 0
            # 元命令(-q/-u/-n/...)先分类;`-q` 直接退出,其余走 on_meta(text 才进模型)
            try:
                from wchat_py.cmdline import classify
                action, arg = classify(text.strip())
            except Exception:
                action, arg = "text", text
            if action == "quit":
                self._force_quit()          # 唯一退出途径:/q —— 清排队消息 + 清取消标志后退出
                return
            if action == "cd":
                # 更换工作目录:在 TUI 主线程里直接处理(要动 cwd + env + UI,不走 worker/on_meta)。
                self._begin_switch_workdir(arg)
                return
            if action in ("model_group_pick", "model_pick"):
                # 底栏两块的键盘等价物(/stg、/stm):直接弹选择弹窗(主线程,不动 worker)。
                if self._busy:
                    self._mount(Text("(上一轮仍在进行,请稍候再切换)", style=_pal["faint"]), sep=False)
                    return
                if action == "model_group_pick":
                    self._open_foot_vendor()
                else:
                    self._open_foot_model()
                return
            if action != "text":
                # 元命令输出(如 -auto 的开启横幅)照常在**内容区**展示;auto 档标记另由
                # 状态区常驻显示(#status,见 _refresh_status)。
                if self._busy:
                    self._mount(Text("(上一轮仍在进行,请稍候…)", style=_pal["faint"]), sep=False)
                    return
                self._busy = True
                self._run_meta(action, arg)
                return
            self._mount_user_echo(text, history=False, force_scroll=True)
            if self._busy:
                # M4:边流式输出边输入 —— 上一轮还在跑时提交不丢弃,进队列;worker 会在下一个
                # 小轮边界把它(们)作为"补充信息"并入本轮;纯问答则本轮结束后自动作为下一轮发。
                self._pending.put(text)
                self._mount(Text("（已加入队列：将在下一小轮或下一轮并入发给模型）", style=_pal["faint"]),
                            sep=False, force_scroll=True)
                return
            self._busy = True
            self._simplest_begin()
            self._run_turn(text)

        def _drain_pending(self):
            """worker(orchestrate)在每小轮边界调用:取出并清空累积的补充消息(线程安全)。

            必须在**进队列后/消费时**补做与主提交一致的占位解析:否则等待期间粘贴的
            图片/文件占位会被当普通文本注入,附件直接丢失。这里返回结构化 dict
            (text/images/warnings),由 session.orchestrate 挂上图片并显示警告。"""
            out = []
            try:
                from wchat_py import repl as _replp
            except Exception:
                _replp = None
            try:
                while True:
                    raw = self._pending.get_nowait()
                    if _replp is not None and not isinstance(raw, dict):
                        try:
                            _prep = _replp.prepare_user_input(str(raw))
                            # 纯文本仍返回字符串(保持 handle_line/poller 的旧契约);
                            # 带图片或解析警告时返回结构化 dict,供 orchestrate 挂图/提示。
                            if not _prep.get("images") and not _prep.get("warnings"):
                                raw = _prep.get("text") or ""
                            else:
                                raw = _prep
                        except Exception:
                            raw = str(raw)
                    out.append(raw)
            except queue.Empty:
                pass
            return out

        @work(thread=True, exclusive=True)
        def _run_turn(self, text):
            # 新一轮开始:清除上一轮可能残留的取消标志(防御性)。
            try:
                from wchat_py import cli as _cli
                _cli.clear_llm_cancel()
            except Exception:
                pass
            o_out, o_err = sys.stdout, sys.stderr
            # -simplest:本轮工具横幅/结果/输出箱等 stdout 不显示,但当作"工具轮边界"信号
            # (转到 _SimplestStdout → _drain 里触发 segment 收尾+新状态行);stderr(报错)照常走 TuiStdout。
            sys.stdout = _SimplestStdout(self) if self._simplest_on() else TuiStdout(self)
            sys.stderr = TuiStdout(self, style="bold red")
            try:
                if _hl_takes_poll:
                    handle_line(text, self.emit, self.stream, self.reason, self._drain_pending)
                else:
                    handle_line(text, self.emit, self.stream, self.reason)
            except Exception as e:
                self.emit("\n处理失败: %r\n" % (e,))
            finally:
                sys.stdout, sys.stderr = o_out, o_err
                self.call_from_thread(self._on_turn_done)

        @work(thread=True, exclusive=True)
        def _run_meta(self, action, arg):
            o_out, o_err = sys.stdout, sys.stderr
            sys.stdout = TuiStdout(self)
            sys.stderr = TuiStdout(self, style="bold red")
            try:
                if action == "clear":
                    self.call_from_thread(self._clear_content)
                elif on_meta is not None:
                    on_meta(action, arg)
                else:
                    self.emit("(未接入元命令处理)\n")
            except Exception as e:
                self.emit("\n处理失败: %r\n" % (e,))
            finally:
                sys.stdout, sys.stderr = o_out, o_err
                self.call_from_thread(self._on_turn_done)

        def _clear_content(self):
            try:
                for c in list(self._content().children):
                    c.remove()
            except Exception:
                pass
            self._has_blocks = False
            self._set_welcome(True)           # 清屏/新对话后内容区空了 → 重新显示欢迎提示

        def _on_turn_done(self):
            # 本轮结束:先判定是否被用户 Ctrl+C 中断(必须在清取消标志之前),再清标志。
            _aborted = bool(getattr(self, "_abort_requested", False))
            try:
                from wchat_py import cancel as _cancel_mod
                _aborted = _aborted or bool(_cancel_mod.cancelled())
            except Exception:
                pass
            self._abort_requested = False
            try:
                from wchat_py import cli as _cli
                _cli.clear_llm_cancel()
            except Exception:
                pass
            # 去掉 Ctrl+C 时挂的「正在中断本轮…」临时提示(完成后不再残留)
            _ah = getattr(self, "_abort_hint", None)
            self._abort_hint = None
            if _ah is not None:
                try:
                    _ah.remove()
                except Exception:
                    pass
            self._drain()
            self._finalize_live()
            self._busy = False
            self._foot_reload_vendor()   # 本轮可能切过厂商/模型 → 重读配置并重画底栏
            self._foot_refresh()
            self._simplest_done(aborted=_aborted)
            # M4 兜底:本轮结束若还有排队消息(纯问答/最后一个小轮之后才到的),作为**下一轮**发出。
            # (有工具轮的场合,它们一般已在 orchestrate 的小轮边界被并入本轮,这里队列已空。)
            try:
                _nxt = self._pending.get_nowait()
            except queue.Empty:
                _nxt = None
            if _nxt is not None:
                self._mount(Text("（发送排队消息）", style=_pal["faint"]))
                self._busy = True
                self._simplest_begin()
                self._run_turn(_nxt)
                return
            try:
                self.query_one("#input", ChatInput).focus()
            except Exception:
                pass
            # 一轮结束按**真实子件数**对账空态:本轮若没留下任何可见块(空回复等),把欢迎提示放回来,
            # 避免内容区空着却一直收着提示(比只靠 _has_blocks 更准;正常有内容时无副作用)。
            try:
                self._set_welcome(len(self._content().children) == 0)
            except Exception:
                pass
            # 若本轮运行期间有后台任务结束(或其事件还没被本轮请求消费),空闲后自动通知
            try:
                self._maybe_bg_notify()
            except Exception:
                pass

        def _force_quit(self):
            """真正退出:丢弃排队消息 + 清取消标志,exit。"""
            try:
                from wchat_py import cli as _cli
                _cli.clear_llm_cancel()
            except Exception:
                pass
            try:
                while True:
                    self._pending.get_nowait()
            except queue.Empty:
                pass
            self.exit()

        def action_maybe_quit(self):
            """Ctrl+C:**永不退出会话**(唯一退出方式是 /q)。
            · 正在跑 → 打断当前轮(可反复按,只是重复打断;已完成部分保留)。
            · 空闲   → 只提示"退出请用 /q",不退出。
            历史上"连按两次强制退出 / 空闲直接退出"违背了 -h 里"Ctrl+C 不会退出"的约定,
            且导致误触关掉整个会话 —— 一并去掉。"""
            if self._busy:
                self._abort_requested = True
                try:
                    self._abort_target_block = (getattr(self, "_simplest_status", None)
                                                or getattr(self, "_last_simplest_block", None))
                except Exception:
                    self._abort_target_block = None
                try:
                    from wchat_py import cli as _cli
                    _cli.request_llm_cancel()
                except Exception:
                    pass
                try:
                    _old = getattr(self, "_abort_hint", None)
                    if _old is not None:
                        try:
                            _old.remove()
                        except Exception:
                            pass
                    self._abort_hint = self._mount(
                        Text("⏹ 正在中断本轮…(退出请用 /q)", style=_pal["faint"]), sep=False)
                except Exception:
                    pass
                return
            # 空闲:不退出,只提示正确退出方式
            try:
                self._mount(Text("（Ctrl+C 不退出;退出会话请输入 /q）", style=_pal["faint"]), sep=False)
            except Exception:
                pass

        def _copy_selection(self):
            """把当前选区复制到剪贴板:先内容区(Screen 选区),再输入框内选区。返回是否复制了。"""
            try:
                sel = self.screen.get_selected_text()
            except Exception:
                sel = None
            if sel:
                try:
                    self.copy_to_clipboard(sel)
                    return True
                except Exception:
                    pass
            try:
                inp = self.query_one("#input", ChatInput)
                t = getattr(inp, "selected_text", "") or ""
                if t:
                    self.copy_to_clipboard(t)
                    return True
            except Exception:
                pass
            return False

        def action_copy_selection(self):
            """mac 常规 cmd+c(super+c):只复制选中,不退出。弹窗打开时不接管。"""
            if len(self.screen_stack) > 1:
                return
            self._copy_selection()

        def action_ctrl_c(self):
            """Ctrl+C:有选中→复制;无选中→打断当前轮/空闲提示,**永不退出会话**(退出用 /q)。"""
            if len(self.screen_stack) > 1:
                # 弹窗里不接管 Ctrl+C(弹窗用 y/n/Esc;这里不退出以免误关)。
                return
            if self._copy_selection():
                return
            self.action_maybe_quit()

    WchatApp.CSS = _css_for_theme(WchatApp.CSS, _theme_mode)
    return WchatApp()


def run_tui(handle_line, *, banner="", on_meta=None, first_turn="", on_workdir_change=None,
            token_info=None):
    try:
        try:
            from wchat_py import clipimg as _clip
            _clip.prune_old_clip_dirs()
        except Exception:
            pass
        try:
            _prune_video_frames()
        except Exception:
            pass
        _app = make_app(handle_line, banner=banner, on_meta=on_meta, first_turn=first_turn,
                        on_workdir_change=on_workdir_change, token_info=token_info)
        # 鼠标捕获开关:Textual 全屏默认开鼠标捕获(\x1b[?1000h 等),终端会把"文件拖拽"当
        # 鼠标事件(=拖了没反应),而非像非 TUI 那样当"粘贴"发路径。设 WCHAT_TUI_MOUSE=0 关掉
        # 捕获 → 拖拽恢复为粘贴路径(配合 App.on_event 的粘贴接管,路径落入输入框);代价是
        # 失去鼠标滚轮/点选。默认保持开(不改现有 UX)。
        _mouse = True
        _me = os.environ.get("WCHAT_TUI_MOUSE")
        if _me is not None:
            _mouse = str(_me).strip().lower() not in ("0", "false", "no", "off")
        _app.run(mouse=_mouse)
    finally:
        # A1:退出 wchat 自动收掉本会话起过的全部后台进程(不留给下次启动)。
        try:
            from wchat_py import bgproc as _bgproc
            _bgproc.kill_all()
        except Exception:
            pass
        try:
            from wchat_py import render as _render
            _render.set_confirm_hook(None)
            _render.set_line_hook(None)
            _render.set_history_hook(None)
            _render.set_term_cols(0)      # 退出 TUI 恢复真实终端宽度
        except Exception:
            pass
        try:
            from wchat_py import clipimg as _clip
            _clip.cleanup_session_clip()
        except Exception:
            pass
        try:
            _cleanup_video_frames()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    def _demo(text, emit, stream, reason):
        reason("(思考中…)")
        import time as _t
        for ch in ("收到:" + text):
            stream(ch)
            _t.sleep(0.01)
        emit("\n")

    sys.exit(run_tui(_demo, banner="wchat TUI 自测(M2)"))