#!/usr/bin/env python3
"""repl 层自检(TUI 共用部分:默认 handler / session_text_handler / placeholders)。

仍被测的是**TUI 也在用**的部分:
  · `_default_meta` 真实现(help/usage/clear/new_session/skill_save/think_full);
  · `session_text_handler` 跨轮累积 + write_final + 输出;
  · `parse_placeholders`(图片占位 → input_images);
  · `_win_to_wsl_path` / `_to_win_path` / `_ps_quote` / `_file_placeholder` 纯转换;
  · WSL 选择器与"打开文件管理器"的**分支优先级**(Windows 原生优先、zenity 只作回退)。
不联网、不真弹窗(对话框与 spawn 全部打桩)。末行 RESULT ...。
"""
import base64
import io
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import wchat_py.repl as _repl  # noqa: E402
from wchat_py.repl import (_default_meta, session_text_handler, parse_placeholders,  # noqa: E402
                           _win_to_wsl_path, _to_win_path, _ps_quote,
                           _file_placeholder, _PLACE_IMG)
from wchat_py.session import Session, messages_list  # noqa: E402

p = f = 0


def ck(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
        print("  ok   %s" % name)
    else:
        f += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


def _cap(fn):
    b = io.StringIO()
    o = sys.stdout
    sys.stdout = b
    try:
        fn()
    finally:
        sys.stdout = o
    return b.getvalue()


class _Restore(object):
    """临时改掉模块属性,离开 with 时还原(每个用例互不影响)。"""

    def __init__(self, mod, **attrs):
        self.mod, self.attrs, self.old = mod, attrs, {}

    def __enter__(self):
        for k, v in self.attrs.items():
            self.old[k] = getattr(self.mod, k, None)
            setattr(self.mod, k, v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(self.mod, k, v)
        return False


class _Px(object):
    """假的 subprocess / shutil 模块:被测代码只用 run/Popen/which 这几样。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)
        self.DEVNULL = subprocess.DEVNULL
        self.SubprocessError = subprocess.SubprocessError


class _PxSys(object):
    """假的 `sys`:**只覆盖 platform**,其余属性原样转发给真 sys。

    为什么需要它:被测函数是**按平台分派**的,而且 macOS 分支排在最前
    (`if sys.platform == "darwin": … elif wsl … elif linux`)。在 macOS 上跑本闸门时,
    即使把 `_is_wsl_env` 桩成 True,WSL/Linux 分支也**永远走不到** ——
    7 条断言因此常红,另 3 条还"假绿"(碰巧走了 darwin 分支也满足断言)。
    2026-12 定位:这不是产品缺陷,是测试没控制住自己的输入。
    要测"WSL/ Linux 分支",就得把 platform 一起桩掉。
    """

    def __init__(self, platform):
        self.platform = platform

    def __getattr__(self, name):
        return getattr(sys, name)


class _Shim(object):
    """假的 subprocess.run 返回值(只带被测代码读的字段)。"""

    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode, self.stderr = stdout, returncode, ""


# 1) _default_meta 真实现(元命令处理,与 TUI 的 on_meta → _default_meta 同路)
ck("-h 打印 help(真实现,非占位)", len(_cap(lambda: _default_meta("help", ""))) > 50)
ck("clear 清屏转义", "\033[H\033[2J" in _cap(lambda: _default_meta("clear", "")))
ck("usage 渲染(含 消息条数)", "消息条数" in _cap(lambda: _default_meta("usage", "", session=Session())))
_ck = _cap(lambda: _default_meta("new_session", "", session=Session()))
ck("new_session 提示", "已开始新会话" in _ck, repr(_ck[:40]))
ck("skill_save 空对话提示", "当前对话为空" in _cap(lambda: _default_meta("skill_save", "", session=Session())))
ck("think_full on 提示含'整段'", "整段" in _cap(lambda: _default_meta("think_full", "on")))

# 2) session_text_handler:跨轮累积 + 输出(直接调用 handler)
_sess = Session()
_buf = io.StringIO()
_h = session_text_handler(_sess, lambda m: ("echo:" + m[-1]["content"], [], None),
                          lambda n, a: "OUT", out=_buf)
_h("p")
_h("q")
ck("session 两轮 msg_count=4", _sess.msg_count == 4, str(_sess.msg_count))
ck("session 每轮输出一行", _buf.getvalue() == "echo:p\necho:q\n", repr(_buf.getvalue()))
ck("session 上下文累积(user/assistant 交替)",
   [m["role"] for m in messages_list(_sess.messages_json)] == ["user", "assistant", "user", "assistant"])

# 3) write_final=False:不整段输出,但 session 仍更新
_b2 = io.StringIO()
_s2 = Session()
_h2 = session_text_handler(_s2, lambda m: ("T", [], None), lambda n, a: "", out=_b2, write_final=False)
_h2("z")
ck("write_final=False 不输出", _b2.getvalue() == "", repr(_b2.getvalue()))
ck("write_final=False 仍更新 session", _s2.msg_count == 2, str(_s2.msg_count))

# 4) parse_placeholders:图片占位行 → 图片路径列表(供 TUI/session 读进 input_images)
_png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
_fd, _img = tempfile.mkstemp(suffix=".png")
os.write(_fd, _png)
os.close(_fd)
try:
    _txt, _imgs = parse_placeholders("看图\n" + _PLACE_IMG + _img + "\u200b")
    ck("parse_placeholders 抽出图片占位路径", _imgs == [_img], repr(_imgs))
    ck("parse_placeholders 普通文本行保留", "看图" in _txt, repr(_txt))
finally:
    os.unlink(_img)

# 5) _win_to_wsl_path
ck("_win_to_wsl_path 盘符转换", _win_to_wsl_path(r"C:\Users\a\a.png") == "/mnt/c/Users/a/a.png")
ck("_win_to_wsl_path 空串", _win_to_wsl_path("") == "")
ck("_win_to_wsl_path 非盘符原样", _win_to_wsl_path("/tmp/x.png") == "/tmp/x.png")

# 5b) _to_win_path:WSL 路径 → Windows 路径(explorer.exe / 对话框定位目录用)
ck("_to_win_path /mnt/c 盘符", _to_win_path("/mnt/c/Users/a") == r"C:\Users\a")
ck("_to_win_path 小写盘符/中文/空格", _to_win_path("/mnt/d/data/图 1.jpg") == r"D:\data\图 1.jpg")
ck("_to_win_path 空串", _to_win_path("") == "")

# 5c) _ps_quote:PowerShell 单引号字面量(路径里的 ' 要写成 '')
ck("_ps_quote 转义单引号", _ps_quote("C:\\a'b") == "'C:\\a''b'", repr(_ps_quote("C:\\a'b")))

# 6) _file_placeholder:图片/文本/跳过 三种 tag
ck("_file_placeholder 图片 tag", _file_placeholder("/x.png").startswith(_PLACE_IMG), repr(_file_placeholder("/x.png")))


# 7) WSL 选择器的**分支优先级**(用户实报:WSL2 里弹出的是 Linux 的 GTK 框)
#    旧实现把 zenity 排在 Windows 原生对话框前面,装了 zenity 的机器永远命中前者。
#    这里把"对话框返回什么"和"zenity 是否被调用"都打桩,专测顺序,不真弹窗。
_fd, _pickfile = tempfile.mkstemp(suffix=".png")
os.write(_fd, b"\x89PNG\r\n")
os.close(_fd)
try:
    _calls = []
    _fake_zenity = lambda cmd, **kw: (_calls.append(list(cmd)),
                                      _Shim(stdout=_pickfile + "\n", returncode=0))[1]

    with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
                  _wsl_pick_files=lambda multiselect=True, default_dir=None: [_pickfile],
                  subprocess=_Px(run=_fake_zenity),
                  shutil=_Px(which=lambda n: "/usr/bin/zenity")):
        _got = _repl._pick_files()
        ck("WSL 下 _pick_files 优先 Windows 原生多选框", _got == [_pickfile], repr(_got))
        ck("WSL 下不再走 zenity(顺序回归)", not any(c[0] == "zenity" for c in _calls), repr(_calls))

    # powershell.exe 不可用/框起不来 → None → 必须回退 zenity,不能当成"用户取消"
    _calls.clear()
    with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
                  _wsl_pick_files=lambda multiselect=True, default_dir=None: None,
                  subprocess=_Px(run=_fake_zenity),
                  shutil=_Px(which=lambda n: "/usr/bin/zenity")):
        _got = _repl._pick_files()
        ck("WSL 原生框不可用时回退 zenity", _got == [_pickfile], repr(_got))
        ck("回退路径确实调了 zenity", any(c[0] == "zenity" for c in _calls), repr(_calls))

    # 用户取消([])不是"不可用"(None):不许回退,否则会二次弹窗
    _calls.clear()
    with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
                  _wsl_pick_files=lambda multiselect=True, default_dir=None: [],
                  subprocess=_Px(run=_fake_zenity),
                  shutil=_Px(which=lambda n: "/usr/bin/zenity")):
        ck("WSL 用户取消不触发 zenity 二次弹窗", _repl._pick_files() == [] and not _calls, repr(_calls))

    # 选文件夹同一条顺序:WSL 先 Windows 原生,再 zenity/kdialog
    _calls.clear()
    with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
                  _wsl_pick_dir=lambda default_dir=None: "/tmp/wsl-dir",
                  subprocess=_Px(run=_fake_zenity),
                  shutil=_Px(which=lambda n: "/usr/bin/zenity")):
        ck("WSL 下 _pick_dir 优先 Windows 原生选文件夹框",
           _repl._pick_dir("/home/x") == "/tmp/wsl-dir" and not _calls, repr(_calls))
finally:
    os.unlink(_pickfile)


# 8) 打开文件管理器:WSL2 必须弹 **Windows 资源管理器**,不是 xdg-open / WSLg 文件管理器
_spawned = []


def _fake_popen(cmd, **kw):
    _spawned.append(list(cmd))


with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
              subprocess=_Px(Popen=_fake_popen),
              shutil=_Px(which=lambda n: r"C:\Windows\explorer.exe" if n == "explorer.exe" else None)):
    _repl.open_in_file_manager("/mnt/c/Users/wzk")
_calls = _spawned[-1] if _spawned else []
ck("WSL 下打开目录用 explorer.exe", bool(_calls) and _calls[0] == "explorer.exe", repr(_calls))
ck("WSL 下 /mnt/c 路径转成 C:\\ 交给 explorer",
   bool(_calls) and _calls[-1] == r"C:\Users\wzk", repr(_calls))
ck("WSL 下不再调用 xdg-open", all(c[0] != "xdg-open" for c in _spawned), repr(_spawned))

# WSL 内部路径(/home/...)要靠 wslpath -w 转成 \\wsl.localhost\... UNC,explorer 才认
_spawned[:] = []
_unc = r"\\wsl.localhost\Ubuntu-24.04\home\wzk\shell-scripts"
with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: True,
              subprocess=_Px(Popen=_fake_popen,
                             run=lambda cmd, **kw: _Shim(stdout=_unc + "\n")),
              shutil=_Px(which=lambda n: ("/mnt/c/Windows/explorer.exe" if n == "explorer.exe"
                                          else "/usr/bin/wslpath"))):
    _repl.open_in_file_manager("/home/wzk/shell-scripts")
_calls = _spawned[-1] if _spawned else []
ck("WSL 内部路径经 wslpath 转成 UNC 交给 explorer", bool(_calls) and _calls[-1] == _unc, repr(_calls))

_spawned[:] = []
with _Restore(_repl, sys=_PxSys("linux"), _is_wsl_env=lambda: False,
              subprocess=_Px(Popen=_fake_popen),
              shutil=_Px(which=lambda n: None)):
    _repl.open_in_file_manager("/tmp")
ck("非 WSL 的 Linux 仍走 xdg-open", bool(_spawned) and _spawned[-1][0] == "xdg-open", repr(_spawned))

# ── /l 载入历史:必须清掉"上一次请求"的用量快照 ────────────────────────────
# 为什么不许留着:那是**上一份对话**的 prompt_tokens,留着会让 /u 和底栏把它当作
# 这份历史的用量显示(数字看着像真的,其实张冠李戴)。清成 0 后两边都退回字节粗算。
_tmpd = tempfile.mkdtemp(prefix="repl_l_")
try:
    _hp = os.path.join(_tmpd, "h.json")
    with open(_hp, "w", encoding="utf-8") as _f:
        _f.write('[{"role":"system","content":"S"},{"role":"user","content":"U"}]')
    _s = Session(messages_json="[]", msg_count=0,
                 last_prompt_tokens=987654, last_cached_tokens=1234, last_image_tokens=56)
    os.environ["WCHAT_HISTORY_DIR"] = _tmpd
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "987654"
    os.environ["WCHAT_LAST_CACHED_TOKENS"] = "1234"
    os.environ["WCHAT_LAST_USAGE_SEEN"] = "1"
    _line_hook_saved = getattr(_repl, "_render_history", None)
    _repl._render_history = lambda *a, **k: None      # 不真渲染
    try:
        _repl._default_meta("list_history", "1", session=_s)
    finally:
        if _line_hook_saved is not None:
            _repl._render_history = _line_hook_saved
    ck("/l 之后 last_prompt_tokens 归零(不张冠李戴)",
       _s.last_prompt_tokens == 0, repr(_s.last_prompt_tokens))
    ck("/l 之后缓存/图片用量也归零", _s.last_cached_tokens == 0 and _s.last_image_tokens == 0,
       "%r/%r" % (_s.last_cached_tokens, _s.last_image_tokens))
    ck("/l 之后环境里的旧 usage 快照被清掉",
       os.environ.get("WCHAT_LAST_PROMPT_TOKENS") is None
       and os.environ.get("WCHAT_LAST_USAGE_SEEN") is None,
       "%r/%r" % (os.environ.get("WCHAT_LAST_PROMPT_TOKENS"),
                  os.environ.get("WCHAT_LAST_USAGE_SEEN")))
    ck("/l 之后消息确实换成那份历史", _s.msg_count == 2, repr(_s.msg_count))
finally:
    import shutil as _sh
    _sh.rmtree(_tmpd, ignore_errors=True)
    for _k in ("WCHAT_HISTORY_DIR", "WCHAT_LAST_PROMPT_TOKENS",
               "WCHAT_LAST_CACHED_TOKENS", "WCHAT_LAST_USAGE_SEEN"):
        os.environ.pop(_k, None)

# ── /l 载入历史**不许污染当前厂商/模型配置** ──────────────────────────────────
# 真实故障(用户实报):deepseek flash 下存了一份历史,下次用 mimo 启动 → /l 载入它 →
# 旧格式历史里带 `model: deepseek-flash`,被回写进 os.environ["WCHAT_MODEL"],
# 而 BASE_URL 仍是 mimo 的 → 下一次请求 400(模型名不属于该厂商)。
# 规矩:历史恢复的是**对话**,不是配置;配置的真源是 ~/.ct/config。
_tmpd2 = tempfile.mkdtemp(prefix="repl_l2_")
try:
    _hp2 = os.path.join(_tmpd2, "deepseek会话.json")
    with open(_hp2, "w", encoding="utf-8") as _f:
        _f.write(json.dumps({
            "model": "deepseek-flash",                 # 旧格式(history.pack)带的快照字段
            "thinking": {"type": "disabled"},
            "messages": [{"role": "system", "content": "S"},
                         {"role": "user", "content": "U"}],
            "title": "deepseek会话",
        }))
    os.environ["WCHAT_HISTORY_DIR"] = _tmpd2
    # 当前环境是 mimo(mimo 端点 + mimo 模型 + 思考开)
    os.environ["WCHAT_MODEL"] = "mimo-v2.5"
    os.environ["FLASH_MODEL"] = "mimo-v2.5"
    os.environ["BASE_URL"] = "https://api.xiaomimimo.com/v1/chat/completions"
    os.environ["WCHAT_THINKING"] = "enabled"
    _s2 = Session(messages_json="[]", msg_count=0, model="mimo-v2.5", thinking="enabled")
    _hdr = []
    _orig_rh = _repl._render_history
    _repl._render_history = lambda msgs, header="": _hdr.append(header)   # 抓抬头看有没有提示
    try:
        _repl._default_meta("list_history", "1", session=_s2)
    finally:
        _repl._render_history = _orig_rh
    ck("/l 载入他厂历史:模型名不被改写(仍是 mimo)",
       os.environ.get("WCHAT_MODEL") == "mimo-v2.5", repr(os.environ.get("WCHAT_MODEL")))
    ck("/l 载入他厂历史:思考档不被改写(仍是 enabled)",
       os.environ.get("WCHAT_THINKING") == "enabled", repr(os.environ.get("WCHAT_THINKING")))
    ck("/l 载入他厂历史:会话对象的 model/thinking 也不被改写",
       _s2.model == "mimo-v2.5" and _s2.thinking == "enabled",
       "%r/%r" % (_s2.model, _s2.thinking))
    ck("/l 载入他厂历史:BASE_URL 原样", "xiaomimimo" in (os.environ.get("BASE_URL") or ""),
       repr(os.environ.get("BASE_URL")))
    ck("/l 载入他厂历史:消息照常换成那份历史", _s2.msg_count == 2, repr(_s2.msg_count))
    # 只提示、不切换 —— 提示里要点出"历史产生于什么",否则用户不知道为什么没跟着变
    _allhdr = "\n".join(_hdr)
    ck("/l 抬头提示历史用的模型", "deepseek-flash" in _allhdr, repr(_allhdr[-200:]))
    ck("/l 抬头提示当前模型且说明不随历史切换",
       "mimo-v2.5" in _allhdr and "不随历史切换" in _allhdr, repr(_allhdr[-200:]))
finally:
    import shutil as _sh2
    _sh2.rmtree(_tmpd2, ignore_errors=True)
    for _k in ("WCHAT_HISTORY_DIR", "WCHAT_MODEL", "FLASH_MODEL", "BASE_URL", "WCHAT_THINKING"):
        os.environ.pop(_k, None)

# ── 思考强度元命令:校验合法值、同步 Session + 环境变量 ──────────────────────
_es = Session()
_e_old = os.environ.get("WCHAT_REASONING_EFFORT")
try:
    _o = _cap(lambda: _default_meta("reasoning_effort", "HIGH", session=_es))
    ck("reasoning_effort 元命令:设 high + 写入会话/环境",
       _es.reasoning_effort == "high" and os.environ.get("WCHAT_REASONING_EFFORT") == "high",
       "%r/%r" % (_es.reasoning_effort, os.environ.get("WCHAT_REASONING_EFFORT")))
    ck("reasoning_effort 元命令:回执说明当前档位", "思考强度已设为 high" in _o, repr(_o))
    _o = _cap(lambda: _default_meta("reasoning_effort", "default", session=_es))
    ck("reasoning_effort 元命令:default 明说不发送字段",
       _es.reasoning_effort == "default" and os.environ.get("WCHAT_REASONING_EFFORT") == "default"
       and "不发送 reasoning_effort" in _o, repr(_o))
    _o = _cap(lambda: _default_meta("reasoning_effort", "ultra", session=_es))
    ck("reasoning_effort 元命令:非法值不改动并列出可用档位",
       _es.reasoning_effort == "default" and os.environ.get("WCHAT_REASONING_EFFORT") == "default"
       and "未知思考强度" in _o and "default / low / medium / high / max" in _o, repr(_o))
finally:
    if _e_old is None:
        os.environ.pop("WCHAT_REASONING_EFFORT", None)
    else:
        os.environ["WCHAT_REASONING_EFFORT"] = _e_old

# ── /l 弹窗内删掉一条后:编号按**当前目录**重新解析,不再用打开菜单时的旧快照 ──
_ld = tempfile.mkdtemp(prefix="repl_l_trash_")
try:
    import time as _time
    from wchat_py import render as _render
    _new = os.path.join(_ld, "new.json")
    _old = os.path.join(_ld, "old.json")
    with open(_new, "w", encoding="utf-8") as _f:
        _f.write(json.dumps([{"role": "system", "content": "S"},
                             {"role": "user", "content": "NEW-MSG"}]))
    with open(_old, "w", encoding="utf-8") as _f:
        _f.write(json.dumps([{"role": "system", "content": "S"},
                             {"role": "user", "content": "OLD-MSG"}]))
    _now = _time.time()
    os.utime(_old, (_now - 100, _now - 100))
    os.utime(_new, (_now, _now))
    _env_bak = {k: os.environ.get(k) for k in
                ("WCHAT_HISTORY_DIR", "WCHAT_CHAT_TITLE", "WCHAT_HISTORY_NAME")}
    _orig_read_line = _render.read_line
    _orig_line_hook = _render._LINE_HOOK[0]
    _orig_rh2 = _repl._render_history
    _seen2 = []
    _repl._render_history = lambda msgs, header="": _seen2.append(msgs)
    try:
        os.environ["WCHAT_HISTORY_DIR"] = _ld
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        os.environ.pop("WCHAT_HISTORY_NAME", None)
        _render.set_line_hook(lambda q, c=None: None)   # 判为 TUI 路径

        # 模拟弹窗里点了 new.json 行尾 × 删除,再输入 1 回车
        def _del_new_and_pick(q, choices=None):
            os.remove(_new)
            return "1"
        _render.read_line = _del_new_and_pick
        _s3 = Session(messages_json="[]", msg_count=0)
        _default_meta("list_history", "", session=_s3)
        _loaded = json.dumps(_seen2[-1], ensure_ascii=False) if _seen2 else ""
        ck("/l 弹窗删掉最新一条后,回车 1 加载剩余里的最新(old.json)",
           "OLD-MSG" in _loaded and "NEW-MSG" not in _loaded, repr(_loaded[:200]))

        # 全部被删:不再按旧快照加载,明确报无历史
        _seen2.clear()
        os.remove(_old)

        def _pick_all_gone(q, choices=None):
            return "1"
        _render.read_line = _pick_all_gone
        _s4 = Session(messages_json="[]", msg_count=0)
        _o4 = _cap(lambda: _default_meta("list_history", "", session=_s4))
        ck("/l 历史被删空后不再按旧快照加载并提示(无历史)",
           not _seen2 and "(无历史)" in _o4, repr(_o4))
    finally:
        _render.read_line = _orig_read_line
        _render._LINE_HOOK[0] = _orig_line_hook
        _repl._render_history = _orig_rh2
        for _k, _v in _env_bak.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v
finally:
    import shutil as _sh3
    _sh3.rmtree(_ld, ignore_errors=True)

print("RESULT total=%d pass=%d fail=%d" % (p + f, p, f))
sys.exit(0 if f == 0 else 1)