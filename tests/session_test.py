#!/usr/bin/env python3
"""session.Session.from_env 自检：env 字段正确读入 + usage_lines 反映真实值。末行 RESULT ...。"""
import base64
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wchat_py.session import (Session, usage_lines, save_history, messages_list, compact_status,
                               model_status_lines, set_pro, set_flash, thinking_on, set_auto,
                               auto_off, add_image, orchestrate_turn, orchestrate, seed_system, enter_auto,
                               record_allow, record_deny, make_checkpoint, Aborted, refresh_usage,
                               PENDING_PREFIX, EFFORT_CHOICES, norm_effort,
                               set_reasoning_effort, trash_history,
                               current_history_filename, history_list)  # noqa: E402
from wchat_py import msgstore  # noqa: E402

p = f = 0


def ck(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
        print("  ok   %s" % name)
    else:
        f += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


env = {
    "CTX_WINDOW": "64000", "TOKEN_THRESHOLD": "50000", "CTX_OVERFLOW_GATE": "90",
    "IMG_PRUNE_EVENTS": "2", "IMG_TOKENS_AUTOCAL": "0", "WCHAT_MODEL": "stub-pro",
    "WCHAT_LAST_PROMPT_TOKENS": "1234", "WCHAT_LAST_CACHED_TOKENS": "1000",
    "WCHAT_LAST_IMAGE_TOKENS": "12", "WCHAT_MSG_COUNT": "7",
}
s = Session.from_env(env)
ck("msg_count", s.msg_count == 7, str(s.msg_count))
ck("ctx_window", s.ctx_window == 64000)
ck("token_threshold", s.token_threshold == 50000)
ck("ctx_overflow_gate", s.ctx_overflow_gate == 90)
ck("img_prune_events", s.img_prune_events == 2)
ck("model", s.model == "stub-pro", s.model)
ck("last_prompt_tokens", s.last_prompt_tokens == 1234)
ck("autocal", s.autocal == 0)

lines = usage_lines(s)
joined = "\n".join(lines)
ck("usage 反映真实 pct", "已用 2%" in joined, joined)          # 1234*100/50000 = 2
ck("usage 有窗口行", "窗口" in joined and "64000 tokens" in joined and "已用 2%" in joined)
ck("usage model=stub-pro", "model=stub-pro" in joined)

# 缺字段容错（空 env → 默认）
s2 = Session.from_env({})
ck("空env默认 ctx_window=0", s2.ctx_window == 0)
ck("空env默认 autocal=1", s2.autocal == 1)
ck("空env model=?", "model=?" in "\n".join(usage_lines(s2)))

# ---- refresh_usage:回填 env 的 usage + 重算活图数(修 /u 图片数恒 0、"没拿到usage") ----
import os as _os  # noqa: E402
_KEYS = ("WCHAT_LAST_USAGE_SEEN", "WCHAT_LAST_PROMPT_TOKENS",
         "WCHAT_LAST_CACHED_TOKENS", "WCHAT_LAST_IMAGE_TOKENS")
_srt_backup = {k: _os.environ.get(k) for k in _KEYS}
try:
    _os.environ.update({"WCHAT_LAST_USAGE_SEEN": "1", "WCHAT_LAST_PROMPT_TOKENS": "5000",
                        "WCHAT_LAST_CACHED_TOKENS": "100", "WCHAT_LAST_IMAGE_TOKENS": "800"})
    s3 = Session()
    s3.messages_json = ('[{"role":"user","content":"看图 [[IMGREF:r11]] 和 [[IMGREF:r22]]"},'
                        '{"role":"user","content":"又见 [[IMGREF:r11]] 同一张"}]')
    # 新口径:活图数 = **请求里真实展开的 image 部件数**,不是"按 ref 去重"。
    # 同一 ref 出现在两条消息里就是 2 个部件(旧口径 set() 只算 1,会把泄漏藏起来)。
    # 前提是先登记 url,否则这些标记根本不会展开成图片。
    from wchat_py import imgstate as _ist
    _ist.reset_image_refs()
    _ist._IMG_URLS["r11"] = "data:image/png;base64,AA"
    _ist._IMG_URLS["r22"] = "data:image/png;base64,BB"
    refresh_usage(s3)
    ck("refresh_usage 回填 prompt tokens", s3.last_prompt_tokens == 5000, str(s3.last_prompt_tokens))
    ck("refresh_usage 回填 cached tokens", s3.last_cached_tokens == 100, str(s3.last_cached_tokens))
    ck("refresh_usage 回填图片计费 tokens", s3.last_image_tokens == 800, str(s3.last_image_tokens))
    ck("refresh_usage 活图数 = 真实部件数(=3,不是按 ref 去重的 2)",
       s3.img_ref_count == 3, str(s3.img_ref_count))
    # 消息里 3 个部件 → usage 的"活图"行应显示 3
    ck("usage 活图行反映真实张数(3)", "3 张在上下文" in "\n".join(usage_lines(s3))
       and "活图" in "\n".join(usage_lines(s3)))
    _ist.reset_image_refs()
    # 没有 USAGE_SEEN 时不动 token(避免把陈旧/粗算当真)
    _os.environ["WCHAT_LAST_USAGE_SEEN"] = "0"
    s4 = Session(); s4.last_prompt_tokens = 0; s4.messages_json = "[]"
    refresh_usage(s4)
    ck("refresh_usage 无 usage 事件时不覆盖 token", s4.last_prompt_tokens == 0, str(s4.last_prompt_tokens))
    ck("refresh_usage 无图时活图=0", s4.img_ref_count == 0, str(s4.img_ref_count))
finally:
    for _k, _v in _srt_backup.items():
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v


# save_history 往返（经 msgstore 原子写）
d = tempfile.mkdtemp()
mj = '[{"role":"user","content":"hi"}]'
path = save_history(d, mj, "s.json", "title-x")
ck("save 落盘", os.path.exists(path), path)
ck("load 回读等值", msgstore.load(path) == messages_list(mj), repr(msgstore.load(path)))
ck("messages_list 容错", messages_list("not json") == [])

# HistorySaver:每答完一轮后台保存(不阻塞)+ 退出同步兜底;WCHAT_FORGET/仅system 跳过
from wchat_py.session import HistorySaver  # noqa: E402
import time as _t2  # noqa: E402
_hd = tempfile.mkdtemp()
_hs = HistorySaver(_hd, "conv-1", "标题")
_mj2 = '[{"role":"system","content":"s"},{"role":"user","content":"hi"},{"role":"assistant","content":"yo"}]'
_hp = _hs.save(_mj2)
ck("HistorySaver.save 同步落盘", bool(_hp) and os.path.exists(_hp), str(_hp))
ck("HistorySaver 落盘含3条消息", (len(msgstore.load(_hp)) == 3) if _hp else False)
ck("HistorySaver 跳过仅 system(<=1)", _hs.save('[{"role":"system","content":"s"}]') == "")
_oe = os.environ.get("WCHAT_FORGET")
os.environ["WCHAT_FORGET"] = "1"
try:
    ck("HistorySaver WCHAT_FORGET=1 跳过", _hs.save(_mj2) == "")
finally:
    if _oe is None:
        os.environ.pop("WCHAT_FORGET", None)
    else:
        os.environ["WCHAT_FORGET"] = _oe
_mj3 = '[{"role":"system","content":"s"},{"role":"user","content":"q2"},{"role":"assistant","content":"a2"}]'
_hs.save_async(_mj3)
for _ in range(100):
    if _hs._last == _mj3:
        break
    _t2.sleep(0.02)
ck("HistorySaver.save_async 后台落盘且更新", _hs._last == _mj3 and msgstore.load(_hp)[-1]["content"] == "a2",
   repr(_hs._last)[:40])
ck("HistorySaver 空串跳过", _hs.save("") == "")

# ── 落盘名解析:不再冻结 chat-<epoch>(修复 -l 加载带标题历史退出另存 epoch 副本)──
# 用户定的口径:已有标题用旧标题名(更新原文件);全新对话首轮答完生成标题再存;
# 生成失败(空/"未命名对话")才退回 chat-<epoch> 防撞名;显式 WCHAT_HISTORY_NAME 最高优先。
from wchat_py.session import resolve_hist_name, ensure_title, save_history_sync  # noqa: E402


class _Sess:                       # 轻量会话桩(只需 messages_json / chat_title)
    def __init__(self, mj, title=""):
        self.messages_json = mj
        self.chat_title = title


def _iso(fn, name=None):
    """隔离跑 fn:临时清掉 WCHAT_CHAT_TITLE(生成过的标题会留在 env,污染后续用例),
    并把 WCHAT_HISTORY_NAME 设为 name(默认清空);结束后两者都还原。"""
    _on = os.environ.get("WCHAT_HISTORY_NAME")
    _ot = os.environ.get("WCHAT_CHAT_TITLE")
    if name is None:
        os.environ.pop("WCHAT_HISTORY_NAME", None)
    else:
        os.environ["WCHAT_HISTORY_NAME"] = name
    os.environ.pop("WCHAT_CHAT_TITLE", None)
    try:
        return fn()
    finally:
        for _k, _v in (("WCHAT_HISTORY_NAME", _on), ("WCHAT_CHAT_TITLE", _ot)):
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v


rv = _iso(lambda: resolve_hist_name(_Sess(_mj2), "EPOCH", lambda m: "生成标题"),
          name="explicit-name")
ck("resolve: 显式 WCHAT_HISTORY_NAME 最高优先", rv == ("explicit-name", True), repr(rv))

_c2 = []
rv2 = _iso(lambda: resolve_hist_name(_Sess(_mj2, "老标题.json"), "EPOCH",
                                     lambda m: (_c2.append(1), "不该生成")[1]))
ck("resolve: 已有标题直接用(更新原文件,不新建 epoch,且不再调 gen)",
   rv2[0] == "老标题.json" and _c2 == [], repr((rv2, _c2)))

_sn = _Sess(_mj2)
_ng = []
rv3 = _iso(lambda: resolve_hist_name(_sn, "EPOCH", lambda m: (_ng.append(1), "新标题")[1]))
ck("resolve: 全新对话生成标题并落回会话/env",
   rv3 == ("新标题", True) and _sn.chat_title == "新标题" and _ng == [1], repr((rv3, _sn.chat_title)))

rv4 = _iso(lambda: resolve_hist_name(_Sess(_mj2), "chat-123", lambda m: "未命名对话"))
ck("resolve: 生成失败兜底名 → 退回 chat-<epoch> 防撞名", rv4 == ("chat-123", False), repr(rv4))

_so = _Sess(_mj2)
_no = [0]


def _gen_once(m):
    _no[0] += 1
    return "只生成一次"


_iso(lambda: (ensure_title(_so, _gen_once), ensure_title(_so, _gen_once)))
ck("ensure_title 每会话只生成一次(第二次走缓存)", _no[0] == 1, str(_no))

# save_turn:已有标题 → 落盘名=标题,且不产生 chat-<epoch> 副本(复现用户看到的重复文件)
_hd2 = tempfile.mkdtemp()
_hs3 = HistorySaver(_hd2, "chat-999", "")
_s_loaded = _Sess(_mj2, "标题A")
_iso(lambda: _hs3.save_turn(_s_loaded, _gen_once))
for _ in range(100):
    if _hs3._last == _mj2:
        break
    _t2.sleep(0.02)
ck("HistorySaver.save_turn 用标题名落盘(无 chat-999 epoch 副本)",
   sorted(os.listdir(_hd2)) == ["标题A.json"], repr(sorted(os.listdir(_hd2))))

# save_turn 在**无标题**时自行生成并据此落盘 —— 纯 TUI 路径没有 _sync_runtime,
# 以前靠这里兜底才第一次有标题;否则 TUI 会话期内永远无标题、退出只能存 epoch 名。
_hd4 = tempfile.mkdtemp()
_hs4 = HistorySaver(_hd4, "chat-777", "")
_s_empty = _Sess(_mj2)                       # 无标题
_gen_calls = []


def _gen_new(m):
    _gen_calls.append(1)
    return "TUI生成标题"


_iso(lambda: _hs4.save_turn(_s_empty, _gen_new))
for _ in range(100):
    if _hs4._last == _mj2:
        break
    _t2.sleep(0.02)
ck("save_turn 无标题时自行生成(纯 TUI 无 _sync_runtime 也能带标题落盘)",
   _gen_calls == [1] and sorted(os.listdir(_hd4)) == ["TUI生成标题.json"]
   and _s_empty.chat_title == "TUI生成标题",
   repr((_gen_calls, sorted(os.listdir(_hd4)), _s_empty.chat_title)))

# save_history_sync:退出兜底也按标题名(不另起 epoch)
_hd3 = tempfile.mkdtemp()
_sp = _iso(lambda: save_history_sync(_Sess(_mj2, "标题B"), _hd3, "chat-888", _gen_once))
ck("save_history_sync 退出兜底按标题名落盘", os.path.basename(_sp) == "标题B.json", repr(_sp))

# compact_status: cur>=threshold => due
s3 = Session.from_env({"TOKEN_THRESHOLD": "100", "WCHAT_LAST_PROMPT_TOKENS": "200"})
cur, th, due = compact_status(s3)
ck("compact due(cur>=th)", due is True and cur == 200 and th == 100, str((cur, th, due)))
s4 = Session.from_env({"TOKEN_THRESHOLD": "100", "WCHAT_LAST_PROMPT_TOKENS": "50"})
ck("compact 不需压缩", compact_status(s4)[2] is False)
s5 = Session.from_env({"TOKEN_THRESHOLD": "0"})
ck("阈值为0 不due", compact_status(s5)[2] is False)

# model_status_lines: auto 开/关
ma = Session.from_env({"WCHAT_MODEL": "stub-pro", "WCHAT_THINKING": "enabled",
                       "WEB_SEARCH_PROVIDER": "openai", "WEB_SEARCH_TIMEOUT": "9",
                       "TOKEN_THRESHOLD": "50000", "WCHAT_AUTO_MODE": "full",
                       "WCHAT_AUTO_APPROVALS": "3", "AUTO_MAX_APPROVALS": "50",
                       "WCHAT_TOOL_ROUND": "2", "MAX_TOOL_ROUNDS": "25",
                       "WCHAT_AUTO_CK_NOTE": "ck-1", "WCHAT_BACKUP_COUNT": "4",
                       "WCHAT_AUDIT_LOG": "/a.log", "WCHAT_RO_COUNT": "2", "WCHAT_RW_COUNT": "1"})
os.environ["WCHAT_TF"] = "1"      # 固定档位,不随宿主环境漂(off=两行+折叠)
j = "\n".join(model_status_lines(ma))
ck("md 模型/思考", "stub-pro" in j and "enabled" in j and "模型" in j and "思考" in j, j)
ck("md 展示档位(tf=1 两行+折叠)", "展示档位" in j and "两行+折叠" in j, j)
ck("md 不再单列 shell 档位(跟 -tf 走,不做第二个开关)", "shell输出" not in j, j)
os.environ.pop("WCHAT_TF", None)
ck("md 联网/阈值", "openai" in j and "超时 9s" in j and "压缩阈值" in j and "50000 tokens" in j)
ck("md auto 开", "full 档 · 已自动放行 3/50 次 · 本轮工具 2/25 轮" in j, j)
ck("md 回滚点/备份/审计", "回滚点" in j and "ck-1 · 备份 4 份 · 审计 /a.log" in j)
ck("md 越界名单", "越界名单" in j and "只读 2 项 / 可写 1 项" in j)
mc = Session.from_env({})
jk = "\n".join(model_status_lines(mc))
ck("md 标题空 => （空）", "标题" in jk and "（空）" in jk, jk)
ck("md auto 关", "auto" in jk and "关闭（权限逐次人工确认）" in jk)

# 切换函数
sw = Session.from_env({"PRO_MODEL": "pro-x", "FLASH_MODEL": "flash-y", "AUTO_TIERS": "sandbox full"})
ck("set_pro", set_pro(sw) == "pro-x" and sw.model == "pro-x")
ck("set_flash = 默认档(flash + 思考开)", set_flash(sw) == "flash-y" and sw.thinking == "enabled")
ck("thinking_on", thinking_on(sw) == "enabled" and sw.thinking == "enabled")
ck("set_auto 合法", set_auto(sw, "full") == "full" and sw.auto_mode == "full")
ck("set_auto 非法", set_auto(sw, "bogus") is None)
ck("auto_off 返回旧值", auto_off(sw) == "full" and sw.auto_mode == "")
ck("add_image 计数", add_image(sw, "/tmp/a.png") == 1 and sw.input_images == ["/tmp/a.png"])

# orchestrate_turn: 多轮累积(user/assistant 交替, msg_count 递增)
ot = Session()


def _echo(msgs):
    return "echo:" + msgs[-1]["content"]


ck("turn1 返回", orchestrate_turn(ot, "hi", _echo) == "echo:hi")
ck("turn1 msg_count=2", ot.msg_count == 2, str(ot.msg_count))
orchestrate_turn(ot, "again", _echo)
ml = messages_list(ot.messages_json)
ck("turn2 msg_count=4", ot.msg_count == 4)
ck("角色交替", [m["role"] for m in ml] == ["user", "assistant", "user", "assistant"], str(ml))
ck("上下文累积", ml[2]["content"] == "again" and ml[1]["content"] == "echo:hi")

# orchestrate: 工具续发闭环 + 配对
oc = Session()
_st = {"n": 0}


def _cl(msgs):
    _st["n"] += 1
    if _st["n"] == 1:
        return "", [{"id": "c1", "name": "list_dir", "arguments": "{}"}], None
    return "final-answer", [], None


_t = orchestrate(oc, "do it", _cl, lambda n, a: "OUT")
_ml = messages_list(oc.messages_json)
ck("orchestrate 最终文本", _t == "final-answer", _t)
ck("orchestrate 角色序列", [m["role"] for m in _ml] == ["user", "assistant", "tool", "assistant"], str([m["role"] for m in _ml]))
ck("tool 配对 id", _ml[2]["tool_call_id"] == _ml[1]["tool_calls"][0]["id"] == "c1")
ck("tool 结果内容", _ml[2]["content"] == "OUT")
ck("msg_count=4", oc.msg_count == 4)


# ── orchestrate: 每小轮边界注入"用户等待时的补充信息"(M4 边输出边输入)──────────────
# poll_queue 在**每个小轮边界(第2轮起)** drain 一次;多条合并成**一条** user,前缀 PENDING_PREFIX;
# 首个小轮不注入;注入位置必须在上一条 tool 结果之后(不能插在 tool_calls 与 tool 之间)。
oi = Session()
_qs = {"n": 0, "polls": []}


def _cl_inject(msgs):
    _qs["n"] += 1
    if _qs["n"] == 1:
        return "", [{"id": "cX", "name": "list_dir", "arguments": "{}"}], None
    return "done", [], None


def _poll_inject():
    # 第一次被 poll(第2小轮)返回两条(验证合并),之后空
    if not _qs["polls"]:
        _qs["polls"].append(1)
        return ["补充A", "补充B"]
    return []


_tr = orchestrate(oi, "原始问题", _cl_inject, lambda n, a: "OUT", poll_queue=_poll_inject)
_mi = messages_list(oi.messages_json)
_roles = [m["role"] for m in _mi]
ck("M4注入:最终文本", _tr == "done", _tr)
ck("M4注入:序列合法(user/assistant/tool/user/assistant)", _roles == ["user", "assistant", "tool", "user", "assistant"], str(_roles))
_inj = [m for m in _mi if m.get("role") == "user" and (m.get("content") or "").startswith(PENDING_PREFIX)]
ck("M4注入:恰好一条合并后的 user", len(_inj) == 1, repr([m.get("content") for m in _mi if m.get("role") == "user"]))
ck("M4注入:合并了 补充A 与 补充B", bool(_inj) and "补充A" in _inj[0]["content"] and "补充B" in _inj[0]["content"], repr(_inj[0]["content"] if _inj else ""))
ck("M4注入:在 tool 结果之后(不在 tool_calls 与 tool 之间)", _roles.index("user") < len(_roles) - 1 and _roles[3] == "user", str(_roles))
# 负对照:不传 poll_queue 时不注入(非 TUI 零改动)
onq = Session()
_qs2 = {"n": 0}


def _cl_noq(msgs):
    _qs2["n"] += 1
    if _qs2["n"] == 1:
        return "", [{"id": "cY", "name": "list_dir", "arguments": "{}"}], None
    return "done", [], None


orchestrate(onq, "原始", _cl_noq, lambda n, a: "OUT")
_mn = messages_list(onq.messages_json)
ck("M4注入负对照:无 poll_queue 时不注入(user 只有原始一条)",
   [m["role"] for m in _mn] == ["user", "assistant", "tool", "assistant"], str([m["role"] for m in _mn]))
ck("M4注入负对照:无 PENDING_PREFIX 消息",
   not any(PENDING_PREFIX in (m.get("content") or "") for m in _mn))



# ── orchestrate: Ctrl+C 保留语义(建议1)──────────────────────────────────────
# 旧语义是"中断即整轮回滚":已经跑完的工具轮(读进来的长上下文)和临中断前流出的半截正文
# 全被丢掉,下一句重发要**再跑一遍工具、再付一次全量输入**。新语义只丢"没跑完的那部分",
# 已完成工具轮 + 半截正文都保留;半截/未执行的 tool_calls 仍不落库(否则下一轮 400)。

def _orphans(ms):
    declared, n = set(), 0
    for m in ms:
        if m.get("role") == "assistant":
            for tc in (m.get("tool_calls") or []):
                declared.add(tc.get("id"))
        elif m.get("role") == "tool":
            if m.get("tool_call_id") not in declared:
                n += 1
    return n


# A: 跑完一轮工具后,第二轮流到一半被打断(带半截正文 + 一个半截 tool_call)
oa = Session()
_sA = {"n": 0}


def _cl_A(m):
    _sA["n"] += 1
    if _sA["n"] == 1:
        return "", [{"id": "c1", "name": "list_dir", "arguments": "{}"}], None
    raise Aborted(text="半截回答", tool_calls=[{"id": "c2", "name": "read_file", "arguments": "{}"}])


try:
    orchestrate(oa, "开始", _cl_A, lambda n, a: "TOOLOUT")
    ck("A 应抛出 Aborted", False)
except Aborted as _eA:
    _mA = messages_list(oa.messages_json)
    ck("A 角色序列(工具轮保留+半截assistant)", [m["role"] for m in _mA] == ["user", "assistant", "tool", "assistant"], str([m["role"] for m in _mA]))
    ck("A 工具结果保留(上下文没白扔)", _mA[2]["content"] == "TOOLOUT" and _mA[2]["tool_call_id"] == "c1", repr(_mA[2]))
    ck("A 半截正文保留", _mA[-1]["content"] == "半截回答", repr(_mA[-1]))
    ck("A 半截assistant无tool_calls", not _mA[-1].get("tool_calls"), repr(_mA[-1]))
    ck("A 半截tool_call未落库(无孤儿)", _orphans(_mA) == 0, str(_mA))
    ck("A kept_msgs=3", _eA.kept_msgs == 3, str(_eA.kept_msgs))
    ck("A msg_count=4", oa.msg_count == 4, str(oa.msg_count))

# B: 同样跑完一轮工具,但第二轮**没有**流出正文就断 → 只保留工具轮,不追加空 assistant
ob = Session()
_sB = {"n": 0}


def _cl_B(m):
    _sB["n"] += 1
    if _sB["n"] == 1:
        return "", [{"id": "c1", "name": "list_dir", "arguments": "{}"}], None
    raise Aborted()


try:
    orchestrate(ob, "开始", _cl_B, lambda n, a: "TOOLOUT")
    ck("B 应抛出 Aborted", False)
except Aborted as _eB:
    _mB = messages_list(ob.messages_json)
    ck("B 空半截不落地(只保留工具轮)", [m["role"] for m in _mB] == ["user", "assistant", "tool"], str([m["role"] for m in _mB]))
    ck("B kept_msgs=2", _eB.kept_msgs == 2, str(_eB.kept_msgs))

# C: 第一轮就断(什么都还没完成)→ 用户句 + 半截正文,别凭空补空 assistant
oc2 = Session()


def _cl_C(m):
    raise Aborted(text="半句")


try:
    orchestrate(oc2, "开始", _cl_C, lambda n, a: "")
    ck("C 应抛出 Aborted", False)
except Aborted as _eC:
    _mC = messages_list(oc2.messages_json)
    ck("C 首轮即断:用户句 + 半截assistant", [m["role"] for m in _mC] == ["user", "assistant"], str([m["role"] for m in _mC]))
    ck("C kept_msgs=1", _eC.kept_msgs == 1, str(_eC.kept_msgs))

# seed_system
sd = Session()
t = seed_system(sd, "BASE", "SKILLS")
_sm = messages_list(sd.messages_json)
ck("seed system 单条", len(_sm) == 1 and _sm[0]["role"] == "system", str(_sm))
ck("seed 合并 base+extra", _sm[0]["content"] == "BASE\n\nSKILLS", repr(_sm[0]["content"]))
ck("seed return 文本", t == "BASE\n\nSKILLS")
ck("seed msg_count=1", sd.msg_count == 1)

# enter_auto
ea = Session.from_env({"AUTO_TIERS": "sandbox full"})
ea.auto_approvals = 5
ck("enter_auto full", enter_auto(ea, "full") == "full" and ea.auto_mode == "full" and ea.auto_approvals == 0,
   str((ea.auto_mode, ea.auto_approvals)))
ck("enter_auto 非法档 None", enter_auto(ea, "bogus") is None)

# 刹车计数
bs = Session.from_env({"AUTO_DENY_STREAK": "2"})
ck("record_allow 计数+清零", record_allow(bs) == 1 and bs.deny_streak == 0)
bs.deny_streak = 1
ck("record_deny 达阈值触发刹车", record_deny(bs) is True and bs.deny_streak == 2)
ck("record_allow 清刹车", record_allow(bs) == 2 and bs.deny_streak == 0)
ck("阈值从 env", bs.deny_streak_max == 2)

# 名单装配 + 回滚点
al = Session.from_env({"AUTO_TIERS": "full", "WCHAT_ALLOW_RO": "a b c", "WCHAT_ALLOW_RW": "x y"})
enter_auto(al, "full")
ck("名单 → ro/rw 计数", (al.ro_count, al.rw_count) == (3, 2), str((al.ro_count, al.rw_count)))
_ck_repo = make_checkpoint(al, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ck("git 仓回滚点 git@", _ck_repo.startswith("git@"), _ck_repo)
ck("非 git 回滚点空", make_checkpoint(al, tempfile.mkdtemp()) == "")

# 图片部件:会话层只存 [[IMGREF:id]] 标记;真正的 image_url 部件在**请求建体时**
# 由 request.expand_refs 用 ref_map 展开(见 request.resolve_inputs)。分两段断言,
# 避免退回到"在会话层要求 list"的旧写法(那会把图片正常工作误判成退化)。
import re as _re
from wchat_py import request as _req, imgstate as _imgstate

_img = os.path.join(tempfile.mkdtemp(), "a.png")
open(_img, "wb").write(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAAMBAQDJ/pLvAAAAAElFTkSuQmCC"))
_si = Session()
_si.input_images = [_img]
_cap = {}


def _cl_img(m):
    _cap["msgs"] = list(m)
    return "ok", [], None


orchestrate(_si, "看看图", _cl_img, lambda n, a: "")
_um = _cap["msgs"][-1]
ck("会话层 user content 是字符串(只放标记)", isinstance(_um["content"], str), str(type(_um["content"])))
_ref_ids = _re.findall(r"\[\[IMGREF:([A-Za-z0-9_]+)\]\]", str(_um["content"]))
ck("会话层含 IMGREF 标记", len(_ref_ids) == 1, repr(_um["content"])[:120])
_ref_map = {i: {"url": _imgstate._IMG_URLS.get(i, "")} for i in _ref_ids}
_ue = _req.expand_refs(_cap["msgs"], _ref_map, "<gone>", "<hint>")[-1]["content"]
ck("请求层 content 是部件数组", isinstance(_ue, list), str(type(_ue)))
_imgs = [p for p in _ue if isinstance(p, dict) and p.get("type") == "image_url"]
ck("请求层含 image_url data:image/png",
   bool(_imgs) and _imgs[0]["image_url"]["url"].startswith("data:image/png"),
   str(_imgs)[:80])
ck("图片消费后清空", _si.input_images == [])

# ── 思考强度:会话级字段 + 合法值校验(菜单/命令与请求都读它) ──────────────────
ck("EFFORT_CHOICES 五档", EFFORT_CHOICES == ("default", "low", "medium", "high", "max"),
   repr(EFFORT_CHOICES))
ck("norm_effort 空/default → default",
   norm_effort("") == "default" and norm_effort(None) == "default" and norm_effort(" Default ") == "default")
ck("norm_effort 去空白转小写", norm_effort(" HIGH ") == "high")
_ef = Session.from_env({"WCHAT_REASONING_EFFORT": " Max "})
ck("Session.from_env 读思考强度并归一", _ef.reasoning_effort == "max", repr(_ef.reasoning_effort))
_ef2 = Session.from_env({})
ck("Session.from_env 缺省思考强度 default", _ef2.reasoning_effort == "default", repr(_ef2.reasoning_effort))
for _v in EFFORT_CHOICES:
    ck("set_reasoning_effort 接受 %s" % _v,
       set_reasoning_effort(_ef, _v) == _v and _ef.reasoning_effort == _v)
_keep = _ef.reasoning_effort
ck("set_reasoning_effort 非法值返回 None 且不改动",
   set_reasoning_effort(_ef, "ultra") is None and _ef.reasoning_effort == _keep)

# ── 历史删除:只移 .trash,拒绝当前正在使用的/非法路径 ─────────────────────────
_hd = tempfile.mkdtemp(prefix="sess_trash_")
try:
    _wa = os.path.join(_hd, "a.json")
    _wb = os.path.join(_hd, "b.json")
    _wc = os.path.join(_hd, "my chat.json")
    _wd = os.path.join(_hd, "dir.json")
    for _pth in (_wa, _wb, _wc):
        with open(_pth, "w", encoding="utf-8") as _fp:
            _fp.write('[{"role":"user","content":"hi"}]')
    os.mkdir(_wd)
    _env_bak = {k: os.environ.get(k) for k in
                ("WCHAT_HISTORY_NAME", "WCHAT_CHAT_TITLE")}
    try:
        os.environ.pop("WCHAT_HISTORY_NAME", None)
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        ck("current_history_filename 无标题为空", current_history_filename() == "")
        os.environ["WCHAT_CHAT_TITLE"] = "a.json"      # /l 载入后就是磁盘 basename
        ck("current_history_filename 已载入 .json 原样保护",
           current_history_filename() == "a.json", repr(current_history_filename()))
        _ok, _why = trash_history(_hd, "a.json")
        ck("禁止删除当前正在使用的历史文件",
           (not _ok) and "当前正在使用" in _why and os.path.exists(_wa), repr((_ok, _why)))
        # 正常生成标题(无 .json)按保存规则映射到 .json
        os.environ["WCHAT_CHAT_TITLE"] = "my chat"
        ck("current_history_filename 非 .json 按保存规则补全",
           current_history_filename() == "my_chat.json", repr(current_history_filename()))
        os.environ["WCHAT_CHAT_TITLE"] = "my chat.json"
        ck("current_history_filename 载入手工空格文件名原样保护",
           current_history_filename() == "my chat.json", repr(current_history_filename()))
        _ok, _why = trash_history(_hd, "my chat.json")
        ck("禁止删除当前使用的带空格历史文件", not _ok and os.path.exists(_wc), repr((_ok, _why)))
        # 显式 WCHAT_HISTORY_NAME 优先保护
        os.environ["WCHAT_CHAT_TITLE"] = "something-else"
        os.environ["WCHAT_HISTORY_NAME"] = "b.json"
        _ok, _why = trash_history(_hd, "b.json")
        ck("WCHAT_HISTORY_NAME 优先保护当前历史文件", not _ok and os.path.exists(_wb),
           repr((_ok, _why)))
        os.environ.pop("WCHAT_HISTORY_NAME", None)
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        # 生成标题恰以 .json 结尾:保存名(清洗后)与实际 basename 都算当前历史
        os.environ["WCHAT_CHAT_TITLE"] = "show config.json"
        ck("current_history_filename 带 .json 生成标题保护实际 basename",
           current_history_filename() == "show config.json", repr(current_history_filename()))
        _ok, _why = trash_history(_hd, "show_config.json")
        ck("title 为 'show config.json' 时也保护保存目标 show_config.json",
           not _ok and "当前正在使用" in _why, repr((_ok, _why)))
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        # 普通标题含斜杠:按 save_history 清洗结果保护(不是只取 basename)
        os.environ["WCHAT_CHAT_TITLE"] = "a/b"
        ck("current_history_filename 非 .json 标题不做 basename 截断",
           current_history_filename() == "ab.json", repr(current_history_filename()))
        os.environ.pop("WCHAT_CHAT_TITLE", None)

        # 非法名字/路径一律拒绝
        for _bad in ("../a.json", "/tmp/a.json", "sub/a.json", ".hidden.json",
                     "a.txt", "dir.json", "", "."):
            _ok, _why = trash_history(_hd, _bad)
            ck("trash_history 拒绝非法名 %r" % _bad, not _ok, repr((_ok, _why)))
        ck("非法尝试未移动任何历史", os.path.exists(_wa) and os.path.exists(_wb))

        # 删除 b.json → 移到 .trash/<时间戳>_b.json,原文件立刻从列表消失,内容保留
        _ok, _dst = trash_history(_hd, "b.json")
        ck("trash_history 成功移入 .trash", _ok and os.path.exists(_dst)
           and os.path.dirname(_dst) == os.path.join(_hd, ".trash"),
           repr((_ok, _dst)))
        ck("原历史文件已不在目录", not os.path.exists(_wb))
        ck("移到 .trash 的文件可恢复(内容一致)",
           bool(_dst) and os.path.exists(_dst)
           and open(_dst, encoding="utf-8").read() == '[{"role":"user","content":"hi"}]')
        ck("history_list 不含 .trash 内文件",
           history_list(_hd) == ["a.json", "dir.json", "my chat.json"], repr(history_list(_hd)))
        # 同名再次删除:目标不覆盖,生成独立备份名
        with open(_wb, "w", encoding="utf-8") as _fp:
            _fp.write("second")
        _ok2, _dst2 = trash_history(_hd, "b.json")
        ck("同秒同名再删不覆盖旧 .trash 文件",
           _ok2 and _dst2 != _dst and os.path.exists(_dst) and os.path.exists(_dst2),
           repr((_ok, _dst, _ok2, _dst2)))
        ck("第二次备份内容保留", bool(_dst2) and open(_dst2, encoding="utf-8").read() == "second")
        _ok, _why = trash_history(_hd, "b.json")
        ck("已不存在的历史返回失败", not _ok and "不存在" in _why, repr((_ok, _why)))
    finally:
        for _k, _v in _env_bak.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v
finally:
    import shutil as _sh
    _sh.rmtree(_hd, ignore_errors=True)

print("RESULT total=%d pass=%d fail=%d" % (p + f, p, f))
sys.exit(0 if f == 0 else 1)