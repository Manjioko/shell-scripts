#!/usr/bin/env python3
"""模型主 loop review 修复闸门(docs/model-loop-review-fixes.md)。

覆盖:
  1. orchestrate 首轮前/工具轮中/overflow 重试压缩不再丢当前 user/tool;
     call_llm/run_tool 异常保留 session; 取消剩余工具不执行且配对完整; usage 回填。
  2. history.drop_orphan_tools 多工具结果保留/残缺清理; Python /l 加载时调用清理。
  3. _call_llm 子进程非零退出、finish_reason 截断、stdin.write 异常。
  4. run_turn 缺 id 合成/空 name 不执行且补配对/返回 int; 异常保护; overflow 重试清残留。
  5. _retry_after_compact changed=False 不谎报重试; web_fetch 截断上限; 主循环工具输出截断。

全离线(临时 CT_HOME/HOME/WORK_ROOT; 不联网).
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


W = tempfile.mkdtemp(prefix="model_loop_review_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WORK_ROOT"] = os.path.join(W, "proj")
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ["WCHAT_API_LOG"] = "0"
os.makedirs(os.environ["HOME"], exist_ok=True)
os.makedirs(os.environ["WORK_ROOT"], exist_ok=True)
for _k in list(os.environ):
    if _k in ("WCHAT_LAST_PROMPT_TOKENS", "WCHAT_LAST_CACHED_TOKENS",
              "WCHAT_LAST_IMAGE_TOKENS", "WCHAT_LAST_COMPLETION_TOKENS",
              "WCHAT_LAST_USAGE_SEEN", "TOKEN_THRESHOLD", "CTX_OVERFLOW_GATE",
              "KEEP_MSGS", "WEB_FETCH_MAX_CHARS", "WEB_MAX_CHARS",
              "TOOL_OUTPUT_MAX_COL", "TOOL_OUTPUT_MAX_LINES"):
        os.environ.pop(_k, None)

from wchat_py import cli, session as S, history as H, compact_run  # noqa: E402
from wchat_py import cancel as CANCEL  # noqa: E402
from wchat_py import repl as REPL, render as RENDER  # noqa: E402


def old_msgs(n_pairs=6):
    m = [{"role": "system", "content": "SYS"}]
    for i in range(n_pairs):
        m.append({"role": "user", "content": "old-u%d" % i})
        m.append({"role": "assistant", "content": "old-a%d" % i})
    return m


def sess_with(n_pairs=6, **kw):
    m = old_msgs(n_pairs)
    s = S.Session(messages_json=json.dumps(m, ensure_ascii=False), msg_count=len(m), **kw)
    return s


# ─────────────────────────── 1. orchestrate 压缩/重试 ───────────────────────────
print("=== 1. orchestrate 压缩/重试不再丢当前轮 ===")
_orig_summarize = compact_run.summarize
compact_run.summarize = lambda text: "SUMMARY"
_saved_env = {k: os.environ.get(k) for k in (
    "WCHAT_LAST_PROMPT_TOKENS", "KEEP_MSGS", "WCHAT_LAST_USAGE_SEEN")}
try:
    # A) 首轮前主动压缩
    os.environ["KEEP_MSGS"] = "4"
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "100"
    sA = sess_with(6, token_threshold=10)
    seenA = []
    def llmA(msgs):
        seenA.append([m.get("content") for m in msgs])
        return ("FINAL-A", [], None)
    rA = S.orchestrate(sA, "NEW-Q-A", llmA, lambda n, a: "OUT", max_rounds=3)
    seen_flatA = [c for call in seenA for c in call if isinstance(c, str)]
    ck("首轮前压缩: 当前用户消息仍在发给模型的消息里",
       any("NEW-Q-A" in c for c in seen_flatA), repr(seenA[-1:])[:300])
    ck("首轮前压缩: 最终保存的历史仍含当前 user",
       any(m.get("content") == "NEW-Q-A" for m in S.messages_list(sA.messages_json)),
       sA.messages_json[:300])
    ck("首轮前压缩: 返回最终文本", rA == "FINAL-A", repr(rA))

    # B) overflow 错误后重试压缩
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "0"
    sB = sess_with(6, token_threshold=1000, ctx_overflow_gate=1)
    callsB = []
    def llmB(msgs):
        callsB.append([m.get("content") for m in msgs])
        if len(callsB) == 1:
            return ("", [], "Error: maximum context length exceeded")
        return ("OK-B", [], None)
    rB = S.orchestrate(sB, "NEW-Q-B", llmB, lambda n, a: "OUT", max_rounds=3)
    flatB2 = [c for c in callsB[-1] if isinstance(c, str)]
    ck("overflow 重试: 第二次请求仍含当前 user",
       len(callsB) == 2 and any("NEW-Q-B" in c for c in flatB2),
       repr(callsB)[-300:])
    ck("overflow 重试: 保存历史含当前 user 与最终回复",
       rB == "OK-B"
       and any(m.get("content") == "NEW-Q-B" for m in S.messages_list(sB.messages_json))
       and any(m.get("content") == "OK-B" for m in S.messages_list(sB.messages_json)),
       sB.messages_json[:300])

    # C) 工具轮中压缩
    os.environ["KEEP_MSGS"] = "5"
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "0"
    sC = sess_with(6, token_threshold=10)
    callsC = []
    def llmC(msgs):
        callsC.append([m.get("content") for m in msgs])
        if len(callsC) == 1:
            os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "100"   # 下一小轮触发压缩
            return ("", [{"id": "tC", "name": "list_dir", "arguments": "{}"}], None)
        return ("FINAL-C", [], None)
    rC = S.orchestrate(sC, "NEW-Q-C", llmC, lambda n, a: "TOOL-C-OUT", max_rounds=3)
    flatC2 = [c for c in callsC[-1] if isinstance(c, str)]
    ck("工具轮中压缩: 第二次请求仍含当前 user 与工具结果",
       len(callsC) == 2 and any("NEW-Q-C" in c for c in flatC2)
       and any("TOOL-C-OUT" in c for c in flatC2),
       repr(callsC)[-320:])
    ck("工具轮中压缩: 保存历史含 user/工具结果/最终回复",
       rC == "FINAL-C"
       and all(any(m.get("content") == x for m in S.messages_list(sC.messages_json))
               for x in ("NEW-Q-C", "TOOL-C-OUT", "FINAL-C")),
       sC.messages_json[:400])
finally:
    compact_run.summarize = _orig_summarize
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# ─────────────────────────── 2. orchestrate 异常 / 取消 / usage / 畸形 ───────────────────────────
print("=== 2. orchestrate 异常保留 / 取消 / usage / 畸形 tool_call ===")
sE = sess_with(2)
def _boom_llm(msgs):
    raise RuntimeError("llm-boom")
saved_err = io.StringIO()
with contextlib.redirect_stderr(saved_err):
    rE = S.orchestrate(sE, "USER-EXC", _boom_llm, lambda n, a: "OUT", max_rounds=2)
_em = S.messages_list(sE.messages_json)
ck("call_llm 内部异常不抛出、返回错误文本且保留当前 user",
   isinstance(rE, str) and "内部异常" in rE and "llm-boom" in rE
   and any(m.get("content") == "USER-EXC" for m in _em),
   repr((rE, _em))[:300])

sT = sess_with(1)
_calls_t = {"n": 0}
def _llm_tool_exc(msgs):
    _calls_t["n"] += 1
    if _calls_t["n"] == 1:
        return ("", [{"id": "tEx", "name": "list_dir", "arguments": "{}"}], None)
    return ("AFTER-TOOL-EXC", [], None)
def _tool_exc(n, a):
    raise RuntimeError("tool-boom")
rT = S.orchestrate(sT, "USER-TOOL-EXC", _llm_tool_exc, _tool_exc, max_rounds=3)
_msT = S.messages_list(sT.messages_json)
_tool_msgsT = [m for m in _msT if m.get("role") == "tool"]
ck("run_tool 异常被转成配对错误结果并继续完成本轮",
   rT == "AFTER-TOOL-EXC" and len(_tool_msgsT) == 1
   and _tool_msgsT[0].get("tool_call_id") == "tEx"
   and "内部异常" in (_tool_msgsT[0].get("content") or "")
   and "tool-boom" in (_tool_msgsT[0].get("content") or ""),
   repr((rT, _msT))[-300:])

# 取消同一批剩余工具
sX = sess_with(1)
CANCEL.clear()
_ranX = []
def _llm_two_tools(msgs):
    if not any(m.get("role") == "tool" for m in msgs):
        return ("", [{"id": "xa", "name": "list_dir", "arguments": "{}"},
                     {"id": "xb", "name": "list_dir", "arguments": "{}"}], None)
    return ("SHOULD-NOT-RUN", [], None)
def _run_cancel_first(n, a):
    _ranX.append(n)
    CANCEL.request()
    return "FIRST-TOOL-OUT"
try:
    try:
        S.orchestrate(sX, "USER-CANCEL", _llm_two_tools, _run_cancel_first, max_rounds=2)
        _ab_ok = False
    except S.Aborted as _ab:
        _ab_ok = True
    _msX = S.messages_list(sX.messages_json)
    _tidsX = [m.get("tool_call_id") for m in _msX if m.get("role") == "tool"]
    ck("取消后同一批剩余工具不再执行",
       len(_ranX) == 1 and _ab_ok, repr(_ranX))
    ck("取消后历史配对仍完整(剩余调用补了未执行结果)",
       _tidsX == ["xa", "xb"]
       and "未执行" in [m.get("content") for m in _msX if m.get("role") == "tool"][1],
       repr(_msX)[-320:])
finally:
    CANCEL.clear()

# usage 回填
sU = S.Session(messages_json=json.dumps([{"role": "system", "content": "S"}]), msg_count=1)
def _llm_usage(msgs):
    os.environ["WCHAT_LAST_USAGE_SEEN"] = "1"
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "321"
    return ("U-OK", [], None)
try:
    S.orchestrate(sU, "Q", _llm_usage, lambda n, a: "OUT", max_rounds=2)
finally:
    os.environ.pop("WCHAT_LAST_USAGE_SEEN", None)
    os.environ.pop("WCHAT_LAST_PROMPT_TOKENS", None)
ck("orchestrate 返回前自行回填 usage 到 session",
   sU.last_prompt_tokens == 321, repr(sU.last_prompt_tokens))

# 畸形 tool_call: 缺 id 合成并执行, 空 name 不执行且补配对
sM = sess_with(1)
_seen_llm_m = []
_ran_m = []
def _llm_malformed(msgs):
    _seen_llm_m.append(json.loads(json.dumps(msgs, ensure_ascii=False)))
    if not any(m.get("role") == "tool" for m in msgs):
        return ("", [{"id": "", "name": "list_dir", "arguments": "{}"},
                     {"id": "badname", "name": "", "arguments": "{}"}], None)
    return ("MALFORMED-DONE", [], None)
def _run_m(n, a):
    _ran_m.append((n, a))
    return "MAL-OUT"
rM = S.orchestrate(sM, "Q-MAL", _llm_malformed, _run_m, max_rounds=3)
_last_m = _seen_llm_m[-1]
_asstM = [m for m in _last_m if m.get("role") == "assistant" and m.get("tool_calls")]
_tcM = (_asstM[-1].get("tool_calls") if _asstM else [])
_toolM = [m for m in _last_m if m.get("role") == "tool"]
ck("畸形调用:缺 id 合成并执行 list_dir;空 name 不执行",
   rM == "MALFORMED-DONE" and len(_ran_m) == 1 and _ran_m[0][0] == "list_dir",
   repr((rM, _ran_m)))
ck("畸形调用:assistant 不写空 function name,两个调用都有配对 tool 结果",
   len(_tcM) == 2
   and [t["function"]["name"] for t in _tcM] == ["list_dir", "__invalid_tool_call__"]
   and [t["id"] for t in _tcM] == ["call_0", "badname"]
   and [(m.get("tool_call_id"), m.get("content")) for m in _toolM]
       == [("call_0", "MAL-OUT"), ("badname", _toolM[1].get("content"))]
   and "缺少工具名" in _toolM[1].get("content", ""),
   repr((_tcM, _toolM))[:400])

# ─────────────────────────── 3. history 清理 + /l ───────────────────────────
print("=== 3. history 多工具清理 + Python /l 接线 ===")
_ms_hist = [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}},
        {"id": "b", "type": "function", "function": {"name": "g", "arguments": "{}"}}]},
    {"role": "tool", "content": "ra", "tool_call_id": "a"},
    {"role": "tool", "content": "rb", "tool_call_id": "b"},
]
_clean_h = H.drop_orphan_tools(json.dumps(_ms_hist))
ck("drop_orphan_tools 保留同一 assistant 的全部并行 tool 结果",
   [m["role"] for m in _clean_h] == ["assistant", "tool", "tool"]
   and [m.get("tool_call_id") for m in _clean_h if m["role"] == "tool"] == ["a", "b"],
   repr(_clean_h))
_ms_hist2 = [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}},
        {"id": "b", "type": "function", "function": {"name": "g", "arguments": "{}"}}]},
    {"role": "tool", "content": "ra", "tool_call_id": "a"},
    {"role": "tool", "content": "orphan", "tool_call_id": "zz"},
]
_c2 = H.drop_orphan_tools(json.dumps(_ms_hist2))
ck("drop_orphan_tools 去掉未配对 tool_call 与孤儿 tool",
   len(_c2) == 2 and len(_c2[0]["tool_calls"]) == 1
   and _c2[0]["tool_calls"][0]["id"] == "a"
   and _c2[1]["tool_call_id"] == "a", repr(_c2))
_ms_hist3 = [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
    {"role": "tool", "content": "wrong", "tool_call_id": "x"},
]
_clean3 = H.drop_orphan_tools(json.dumps(_ms_hist3))
ck("drop_orphan_tools 缺失结果的空 assistant 整体剔除(不留残缺 tool_calls)",
   _clean3 == [], repr(_clean3))
_ms_hist4 = [
    {"role": "assistant", "content": "keep-me", "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
]
_clean4 = H.drop_orphan_tools(json.dumps(_ms_hist4))
ck("drop_orphan_tools 有正文的 assistant 降级为普通消息",
   len(_clean4) == 1 and _clean4[0]["content"] == "keep-me"
   and "tool_calls" not in _clean4[0], repr(_clean4))

# Python /l history load runs cleanup
_hd = os.path.join(W, "hist_l")
os.makedirs(_hd, exist_ok=True)
_bad_hist = os.path.join(_hd, "bad.json")
with open(_bad_hist, "w", encoding="utf-8") as _f:
    json.dump({"messages": [
        {"role": "system", "content": "OLDSYS"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}},
            {"id": "b", "type": "function", "function": {"name": "g", "arguments": "{}"}}]},
        {"role": "tool", "content": "ra", "tool_call_id": "a"},
        {"role": "tool", "content": "rb", "tool_call_id": "b"},
        {"role": "tool", "content": "orphan", "tool_call_id": "zz"},
    ]}, _f)
_old_env_l = {k: os.environ.get(k) for k in ("WCHAT_HISTORY_DIR",)}
_old_rl = RENDER.read_line
_old_rh = REPL._render_history
_old_lh = RENDER._LINE_HOOK[0]
try:
    os.environ["WCHAT_HISTORY_DIR"] = _hd
    RENDER._LINE_HOOK[0] = None
    RENDER.read_line = lambda q, choices=None: "1"
    REPL._render_history = lambda *a, **k: None
    _sessL = S.Session(messages_json="[]", msg_count=0)
    _bufL = io.StringIO()
    with contextlib.redirect_stdout(_bufL):
        REPL._default_meta("list_history", "1", session=_sessL)
    _msL = S.messages_list(_sessL.messages_json)
    _rolesL = [m.get("role") for m in _msL]
    ck("/l 载入历史调用 drop_orphan_tools: 两个 tool 结果保留、孤儿删除",
       _rolesL[:2] == ["system", "user"] and _rolesL[2:] == ["assistant", "tool", "tool"]
       and [m.get("tool_call_id") for m in _msL if m.get("role") == "tool"] == ["a", "b"],
       repr(_msL))
    ck("/l 载入后 system 已刷新且不再有孤儿 tool",
       _msL and "OLDSYS" not in (_msL[0].get("content") or "")
       and not any(m.get("content") == "orphan" for m in _msL),
       repr(_msL[:2]))
finally:
    RENDER.read_line = _old_rl
    REPL._render_history = _old_rh
    RENDER._LINE_HOOK[0] = _old_lh
    for k, v in _old_env_l.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# ─────────────────────────── 4. _call_llm rc / finish / stdin ───────────────────────────
print("=== 4. _call_llm 子进程退出码 / finish_reason / stdin 异常 ===")
class _FakeStdin(object):
    def __init__(self, fail=False):
        self.fail = fail
    def write(self, s):
        if self.fail:
            raise BrokenPipeError("pipe closed")
    def close(self):
        pass

class _FakeStdout(object):
    def __init__(self, lines):
        self._l = lines
    def __iter__(self):
        return iter(self._l)

def _fake_popen_factory(events, rc=0, stdin_fail=False):
    lines = [json.dumps(e, ensure_ascii=False) + "\n" for e in events]
    class _P(object):
        def __init__(self, argv, **kw):
            self.stdin = _FakeStdin(stdin_fail)
            self.stdout = _FakeStdout(lines)
            self.returncode = rc
        def poll(self):
            return rc
        def wait(self):
            return rc
        def kill(self):
            pass
    return _P

_orig_popen = subprocess.Popen
try:
    subprocess.Popen = _fake_popen_factory([{"t": "text", "v": "partial"}], rc=2)
    _t, _tc, _err = cli._call_llm([{"role": "user", "content": "x"}], "m")
    ck("子进程非零退出且无 error 事件 → 返回 error 而非空成功",
       _err is not None and "rc=2" in _err, repr((_t, _tc, _err)))

    subprocess.Popen = _fake_popen_factory(
        [{"t": "text", "v": "abc"}, {"t": "done", "v": "length"}], rc=0)
    _eb = io.StringIO()
    with contextlib.redirect_stderr(_eb):
        _t, _tc, _err = cli._call_llm([{"role": "user", "content": "x"}], "m")
    ck("finish_reason=length → 返回文本带可见截断告警",
       _err is None and _t.startswith("abc") and "最大长度上限" in _t
       and "length" in _t, repr(_t))
    ck("finish_reason=length → stderr 也有告警",
       "最大长度上限" in _eb.getvalue(), repr(_eb.getvalue()))

    subprocess.Popen = _fake_popen_factory([], rc=0, stdin_fail=True)
    _t, _tc, _err = cli._call_llm([{"role": "user", "content": "x"}], "m")
    ck("stdin.write 异常被捕获为 error(不抛)",
       _err is not None and "无法向模型子进程发送请求" in _err, repr(_err))

    subprocess.Popen = _fake_popen_factory(
        [{"t": "text", "v": "ok"}, {"t": "done", "v": "stop"}], rc=0)
    _eb2 = io.StringIO()
    with contextlib.redirect_stderr(_eb2):
        _t, _tc, _err = cli._call_llm([{"role": "user", "content": "x"}], "m")
    ck("正常 stop 不附告警",
       _err is None and _t == "ok" and _eb2.getvalue() == "", repr((_t, _eb2.getvalue())))
finally:
    subprocess.Popen = _orig_popen

# ─────────────────────────── 5. run_turn 契约 / 异常 / 重试清理 ───────────────────────────
print("=== 5. run_turn 缺 id/空 name/异常/overflow 重试 ===")
_orig_call = cli._call_llm
_orig_sysp = cli._system_prompt_text
_orig_tool = cli._run_tool
_orig_compact = compact_run.compact
try:
    cli._system_prompt_text = lambda: "SYS"
    # 缺 id: 合成 call_0 并执行;返回 int 0
    _rt_calls = []
    def _llm_rt1(msgs, model="", on_text=None, on_reason=None):
        _rt_calls.append(json.loads(json.dumps(msgs, ensure_ascii=False)))
        if len(_rt_calls) == 1:
            return ("", [{"id": "", "name": "list_dir", "arguments": "{}"}], None)
        return ("RT-DONE", [], None)
    _rt_ran = []
    cli._call_llm = _llm_rt1
    cli._run_tool = lambda n, a: (_rt_ran.append((n, a)) or "RT-OUT")
    _buf = io.StringIO()
    with contextlib.redirect_stdout(_buf):
        _rc = cli.run_turn("Q", "m", max_rounds=3)
    _last_rt = _rt_calls[-1]
    _asst_rt = [m for m in _last_rt if m.get("role") == "assistant" and m.get("tool_calls")]
    _tool_rt = [m for m in _last_rt if m.get("role") == "tool"]
    ck("run_turn 缺 id: 合成 call_0 并执行、返回 int 0(不再返回三元组)",
       _rc == 0 and isinstance(_rc, int) and len(_rt_ran) == 1
       and _rt_ran[0][0] == "list_dir"
       and _asst_rt and _asst_rt[0]["tool_calls"][0]["id"] == "call_0"
       and _tool_rt and _tool_rt[0]["tool_call_id"] == "call_0",
       repr((_rc, _rt_ran, _tool_rt))[:300])

    # 空 name: 不执行、补配对结果、assistant 不写空 name
    _rt_calls2 = []
    def _llm_rt2(msgs, model="", on_text=None, on_reason=None):
        _rt_calls2.append(json.loads(json.dumps(msgs, ensure_ascii=False)))
        if len(_rt_calls2) == 1:
            return ("", [{"id": "x", "name": "", "arguments": "{}"}], None)
        return ("RT2-DONE", [], None)
    _rt_ran2 = []
    cli._call_llm = _llm_rt2
    cli._run_tool = lambda n, a: (_rt_ran2.append(n) or "NO")
    with contextlib.redirect_stdout(io.StringIO()):
        _rc2 = cli.run_turn("Q", "m", max_rounds=3)
    _last_rt2 = _rt_calls2[-1]
    _asst2 = [m for m in _last_rt2 if m.get("role") == "assistant" and m.get("tool_calls")]
    _tool2 = [m for m in _last_rt2 if m.get("role") == "tool"]
    ck("run_turn 空 name: 不执行、补配对错误结果、assistant 用占位名",
       _rc2 == 0 and _rt_ran2 == [] and _tool2
       and _tool2[0].get("tool_call_id") == "x"
       and "缺少工具名" in (_tool2[0].get("content") or "")
       and _asst2 and _asst2[0]["tool_calls"][0]["function"]["name"] == "__invalid_tool_call__",
       repr((_rc2, _rt_ran2, _tool2))[:300])

    # 工具异常不崩、配对回传
    _rt_calls3 = []
    def _llm_rt3(msgs, model="", on_text=None, on_reason=None):
        _rt_calls3.append(json.loads(json.dumps(msgs, ensure_ascii=False)))
        if len(_rt_calls3) == 1:
            return ("", [{"id": "tx", "name": "list_dir", "arguments": "{}"}], None)
        return ("RT3-DONE", [], None)
    def _tool_boom(n, a):
        raise RuntimeError("tool-run-turn-boom")
    cli._call_llm = _llm_rt3
    cli._run_tool = _tool_boom
    with contextlib.redirect_stdout(io.StringIO()):
        _rc3 = cli.run_turn("Q", "m", max_rounds=3)
    _tool3 = [m for m in _rt_calls3[-1] if m.get("role") == "tool"]
    ck("run_turn 工具异常转成配对错误结果并继续",
       _rc3 == 0 and _tool3 and _tool3[0].get("tool_call_id") == "tx"
       and "内部异常" in (_tool3[0].get("content") or ""), repr(_tool3))

    # LLM 异常返回 1
    def _llm_rt_boom(msgs, model="", on_text=None, on_reason=None):
        raise RuntimeError("llm-run-turn-boom")
    cli._call_llm = _llm_rt_boom
    _eb3 = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(_eb3):
        _rc4 = cli.run_turn("Q", "m", max_rounds=2)
    ck("run_turn _call_llm 普通异常返回 1 且输出错误",
       _rc4 == 1 and "内部异常" in _eb3.getvalue()
       and "llm-run-turn-boom" in _eb3.getvalue(), repr((_rc4, _eb3.getvalue())))

    # overflow 重试清残留文本/思考/流箱
    _rt_calls5 = []
    def _llm_rt5(msgs, model="", on_text=None, on_reason=None):
        _rt_calls5.append(1)
        if len(_rt_calls5) == 1:
            return ("PARTIAL-STALE", [], "maximum context length exceeded")
        return ("", [], None)
    compact_run.compact = lambda sess, **kw: (True, 0, 0, 0)
    cli._call_llm = _llm_rt5
    _buf5 = io.StringIO()
    with contextlib.redirect_stdout(_buf5):
        _rc5 = cli.run_turn("Q", "m", max_rounds=2)
    ck("run_turn overflow 重试前清掉失败尝试的 residual last_text",
       _rc5 == 0 and len(_rt_calls5) == 2
       and "PARTIAL-STALE" not in _buf5.getvalue(), repr((_rc5, _buf5.getvalue())))

    # 端点拒绝图片:回收活图并自动重试不带图(run_turn 与 orchestrate 同口径)
    from wchat_py import imgstate as _IST
    _IST.reset_image_refs()
    _IST.register_image_url("/tmp/fake-vision.png", "data:image/png;base64,AA", 768, src="user")
    _rt_vcalls = []
    def _llm_rt_v(msgs, model="", on_text=None, on_reason=None):
        _rt_vcalls.append(1)
        if len(_rt_vcalls) == 1:
            return ("", [], "错误:当前模型不支持图片输入")
        return ("V-OK", [], None)
    cli._call_llm = _llm_rt_v
    _buf_v = io.StringIO()
    with contextlib.redirect_stdout(_buf_v):
        _rc_v = cli.run_turn("Q", "m", max_rounds=3)
    ck("run_turn 端点拒图: 回收活图并自动重试一次、不再报错",
       _rc_v == 0 and len(_rt_vcalls) == 2 and _IST.live_stats()[0] == 0
       and "不支持图片输入" in _buf_v.getvalue(), repr((_rc_v, len(_rt_vcalls), _buf_v.getvalue())))
    _IST.reset_image_refs()

    # _retry_after_compact compact changed=False 不谎报重试
    class _RS(object):
        messages_json = json.dumps(old_msgs(6), ensure_ascii=False)
        last_prompt_tokens = 0
        token_threshold = 1
        ctx_overflow_gate = 100
        _retry_done = False
    _rs = _RS()
    compact_run.compact = lambda sess, **kw: (False, 0, 0, 0)
    _ok_nochange = cli._retry_after_compact(_rs, [{"role": "user", "content": "x"}],
                                            "maximum context length exceeded")
    ck("_retry_after_compact compact 未改变时返回 False 且标记不再试",
       _ok_nochange is False and _rs._retry_done is True, repr((_ok_nochange, _rs._retry_done)))
finally:
    cli._call_llm = _orig_call
    cli._system_prompt_text = _orig_sysp
    cli._run_tool = _orig_tool
    compact_run.compact = _orig_compact

# ─────────────────────────── 6. web_fetch 上限 + 主循环工具输出截断 ───────────────────────────
print("=== 6. web_fetch 上限 + 主循环统一工具输出截断 ===")
import urllib.request as _UR  # noqa: E402
_orig_urlopen = _UR.urlopen
class _Resp(object):
    def __init__(self, body):
        self.body = body
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self.body

def _fake_urlopen(req, timeout=None):
    return _Resp(("<html><body><p>" + "x" * 5000 + "</p></body></html>").encode("utf-8"))

_old_web_env = {k: os.environ.get(k) for k in (
    "WEB_FETCH_MAX_CHARS", "WEB_MAX_CHARS", "TOOL_OUTPUT_MAX_COL")}
try:
    _UR.urlopen = _fake_urlopen
    os.environ["WEB_FETCH_MAX_CHARS"] = "500"
    _wf = cli._run_tool("web_fetch", json.dumps({"url": "https://example.invalid"}))
    ck("web_fetch 超长按 WEB_FETCH_MAX_CHARS 截断并说明",
       len(_wf) < 900 and "内容过长仅返回前 500 字符" in _wf, repr(_wf[:120]))

    os.environ.pop("WEB_FETCH_MAX_CHARS", None)
    os.environ["WEB_MAX_CHARS"] = "300"
    _wf2 = cli._run_tool("web_fetch", json.dumps({"url": "https://example.invalid"}))
    ck("web_fetch 兼容旧名 WEB_MAX_CHARS",
       len(_wf2) < 600 and "内容过长仅返回前 300 字符" in _wf2, repr(_wf2[:120]))

    # 主循环统一截断：任意工具返回 50KB 单行，进消息前也必须被截
    os.environ["TOOL_OUTPUT_MAX_COL"] = "200"
    sW = S.Session(messages_json=json.dumps([{"role": "system", "content": "S"}]), msg_count=1)
    _wc = {"n": 0}
    def _llm_w(msgs):
        _wc["n"] += 1
        if _wc["n"] == 1:
            return ("", [{"id": "w1", "name": "list_dir", "arguments": "{}"}], None)
        return ("W-DONE", [], None)
    S.orchestrate(sW, "Q-W", _llm_w, lambda n, a: "Z" * 50000, max_rounds=3)
    _wt = [m for m in S.messages_list(sW.messages_json) if m.get("role") == "tool"]
    ck("主循环对非 shell 工具输出统一过上下文截断",
       _wt and len(_wt[0].get("content") or "") < 5000
       and "该行过长已截断" in (_wt[0].get("content") or ""),
       repr(len(_wt[0].get("content") or "")) if _wt else "no tool msg")
finally:
    _UR.urlopen = _orig_urlopen
    for k, v in _old_web_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)
