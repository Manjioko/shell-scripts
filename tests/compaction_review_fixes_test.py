#!/usr/bin/env python3
"""上下文压缩（compaction）review 修复闸门(docs/compaction-review-fixes.md)。

覆盖:
  1. SUMMARY_PIN_MAX 合并路径摘要失败仍保留旧摘要；成功时合并为新摘要。
  2. KEEP_MSGS=0/-1/abc 不崩溃；边界文案不误报。
  3. summarize_chunked 分块/合并/摘要上限/单条裁剪；分段失败返回空。
  4. render_for_summary 保留带 tool_calls 的 assistant 正文。
  5. token-aware 尾部裁剪：巨型尾部消息被收紧，仍保留最后消息且不以 tool 开头。
  6. COMPACT_MAX_PER_TURN 限制每轮自动压缩次数。
  7. overflow 粗算包含 tools schema；context_length_exceeded 识别为 sig。
  8. summarize 回退 reasoning_content 并透传 timeout。

全离线（临时 CT_HOME/HOME/WORK_ROOT；摘要/模型调用全部打桩）。
"""
import contextlib
import io
import json
import os
import shutil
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


W = tempfile.mkdtemp(prefix="compact_review_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WORK_ROOT"] = os.path.join(W, "proj")
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ["WCHAT_API_LOG"] = "0"
os.makedirs(os.environ["HOME"], exist_ok=True)
os.makedirs(os.environ["WORK_ROOT"], exist_ok=True)
for _k in list(os.environ):
    if _k in ("KEEP_MSGS", "SUMMARY_PIN_MAX", "SUMMARY_CHUNK_CHARS", "SUMMARY_MAX_CHARS",
              "SUMMARY_MSG_MAX_CHARS", "COMPACT_TAIL_MAX_TOKENS", "COMPACT_MAX_PER_TURN",
              "COMPACT_TIMEOUT", "WCHAT_LAST_PROMPT_TOKENS", "TOKEN_THRESHOLD"):
        os.environ.pop(_k, None)

from wchat_py import compact_run as CR, compaction, msg, cli, looputil  # noqa: E402
from wchat_py import session as S  # noqa: E402


def sess_from(msgs, **kw):
    return S.Session(messages_json=json.dumps(msgs, ensure_ascii=False),
                     msg_count=len(msgs), **kw)


_orig_summarize = CR.summarize
try:
    # ─────────────────────────── 1. PIN_MAX 合并失败保旧摘要 ───────────────────────────
    print("=== 1. SUMMARY_PIN_MAX 合并失败不丢旧摘要 ===")
    def _pin_msgs():
        m = [{"role": "system", "content": "S"}]
        for i in range(1, 5):
            m.append({"role": "user", "content": CR.SUMMARY_PREFIX + "\nOLD%d" % i})
        for i in range(20):
            m.append({"role": "user" if i % 2 == 0 else "assistant", "content": "n%d" % i})
        return m

    os.environ["KEEP_MSGS"] = "5"
    os.environ["SUMMARY_PIN_MAX"] = "4"
    CR.summarize = lambda text: ""
    s1 = sess_from(_pin_msgs(), token_threshold=100000)
    b1 = io.StringIO()
    with contextlib.redirect_stdout(b1):
        r1 = CR.compact(s1, auto=True)
    out1 = json.loads(s1.messages_json)
    sum1 = [m for m in out1 if (m.get("content") or "").startswith(CR.SUMMARY_PREFIX)]
    ck("pinmax 触发 + 摘要失败：旧摘要一条不丢",
       r1[0] is True and len(sum1) == 4
       and all(("OLD%d" % i) in (sum1[i - 1].get("content") or "") for i in range(1, 5)),
       repr(out1[:8])[:320])
    ck("pinmax 失败文案不再说'保留 0 条旧摘要'",
       "保留 system + 4 条旧摘要" in b1.getvalue()
       and "0 条旧摘要" not in b1.getvalue(), repr(b1.getvalue())[-240:])

    CR.summarize = lambda text: "NEW-MERGED"
    s2 = sess_from(_pin_msgs(), token_threshold=100000)
    b2 = io.StringIO()
    with contextlib.redirect_stdout(b2):
        r2 = CR.compact(s2, auto=True)
    out2 = json.loads(s2.messages_json)
    sum2 = [m for m in out2 if (m.get("content") or "").startswith(CR.SUMMARY_PREFIX)]
    ck("pinmax 触发 + 摘要成功：旧摘要合并为 1 条新摘要",
       r2[0] is True and len(sum2) == 1 and "NEW-MERGED" in sum2[0]["content"]
       and "OLD1" not in json.dumps(out2, ensure_ascii=False), repr(out2[:5])[:260])

    # 旧摘要条数 > 保留条数时合并旧摘要也必须清掉 tail 里的旧摘要
    _many_pin = [{"role": "system", "content": "S"}] + [
        {"role": "user", "content": CR.SUMMARY_PREFIX + "\nOLD%d" % i}
        for i in range(1, 6)] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "n%d" % i}
        for i in range(10)]
    os.environ["KEEP_MSGS"] = "14"
    os.environ["SUMMARY_PIN_MAX"] = "4"
    CR.summarize = lambda text: "NEW-MERGE-ALL"
    _sp = sess_from(_many_pin, token_threshold=100000)
    with contextlib.redirect_stdout(io.StringIO()):
        _rp = CR.compact(_sp, auto=True)
    _op = json.loads(_sp.messages_json)
    _sums = [m for m in _op if (m.get("content") or "").startswith(CR.SUMMARY_PREFIX)]
    ck("合并旧摘要且旧摘要数>KEEP_MSGS: 只剩 1 条新摘要、无 OLD 残留",
       _rp[0] is True and len(_sums) == 1 and "NEW-MERGE-ALL" in _sums[0]["content"]
       and "OLD" not in json.dumps(_op, ensure_ascii=False), repr(_sums)[:300])
    CR.summarize = lambda text: ""
    _sp2 = sess_from(_many_pin, token_threshold=100000)
    _sp2.last_prompt_tokens = 777
    with contextlib.redirect_stdout(io.StringIO()):
        _rp2 = CR.compact(_sp2, auto=True)
    _op2 = json.loads(_sp2.messages_json)
    _sums2 = [m for m in _op2 if (m.get("content") or "").startswith(CR.SUMMARY_PREFIX)]
    ck("合并旧摘要失败且旧摘要数>KEEP_MSGS: 5 条旧摘要全部保留",
       len(_sums2) == 5 and all(("OLD%d" % i) in json.dumps(_op2, ensure_ascii=False)
                                for i in range(1, 6)), repr([m["content"][:20] for m in _sums2]))
    ck("历史未改变时 compact 返回 changed=False 且不清 token 计数",
       _rp2[0] is False and _sp2.last_prompt_tokens == 777, repr((_rp2, _sp2.last_prompt_tokens)))
    CR.summarize = lambda text: "SUM"

    # ─────────────────────────── 2. KEEP_MSGS 边界 ───────────────────────────
    print("=== 2. KEEP_MSGS 夹紧与边界文案 ===")
    CR.summarize = lambda text: "SUM"
    _base20 = [{"role": "system", "content": "S"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "m%d" % i}
        for i in range(19)]
    for _v in ("0", "-1", "abc"):
        os.environ["KEEP_MSGS"] = _v
        s = sess_from(list(_base20), token_threshold=100000)
        try:
            _r = CR.compact(s, auto=True)
            _ok = isinstance(_r, tuple) and len(_r) == 4
            json.loads(s.messages_json)
        except Exception as _e:
            _ok = False
            _r = "%s: %s" % (type(_e).__name__, _e)
        ck("KEEP_MSGS=%s 不抛异常且结果合法" % _v, _ok, repr(_r))

    os.environ["KEEP_MSGS"] = "16"
    _msgs17 = [{"role": "system", "content": "S"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "x%d" % i}
        for i in range(16)]
    s17 = sess_from(_msgs17, token_threshold=100000)
    b17 = io.StringIO()
    with contextlib.redirect_stdout(b17):
        r17 = CR.compact(s17, auto=False)
    ck("total=keep+1 文案说未达门槛(不甩锅成'工具链过长')",
       r17[0] is False and "未达到压缩门槛" in b17.getvalue()
       and "工具链过长" not in b17.getvalue(),
       repr(b17.getvalue()))

    # ─────────────────────────── 3. summarize_chunked / 单条裁剪 ───────────────────────────
    print("=== 3. summarize_chunked 分块/上限/失败与消息裁剪 ===")
    _env_save = {k: os.environ.get(k) for k in (
        "SUMMARY_CHUNK_CHARS", "SUMMARY_MAX_CHARS", "SUMMARY_MSG_MAX_CHARS")}
    try:
        os.environ["SUMMARY_CHUNK_CHARS"] = "50"
        os.environ["SUMMARY_MAX_CHARS"] = "20"
        _calls = []
        def _fake_sum(text):
            _calls.append(text)
            if "分段摘要" in text:
                return "合并" + "Q" * 40
            return "段" + "P" * 40
        CR.summarize = _fake_sum
        _out = CR.summarize_chunked("A" * 120)
        ck("长文本按块拆分并合并(3 段 + 1 次合并)",
           len(_calls) == 4 and ("A" * 50) in _calls[0]
           and ("A" * 50) in _calls[1] and ("A" * 20) in _calls[2],
           "calls=%d lens=%r" % (len(_calls), [len(x) for x in _calls]))
        ck("最终摘要受 SUMMARY_MAX_CHARS 限制且有省略号",
           len(_out) <= 20 and "…" in _out, repr(_out))

        def _fail_one(text):
            return "" if "BAD" in text else "OK"
        CR.summarize = _fail_one
        os.environ["SUMMARY_CHUNK_CHARS"] = "20"
        _fail = CR.summarize_chunked("A" * 20 + "BAD" + "A" * 20)
        ck("任一分段摘要失败 → summarize_chunked 返回空", _fail == "", repr(_fail))

        _long = "HEAD" + "x" * 2000 + "TAIL"
        _rs = msg.render_for_summary([{"role": "tool", "content": _long}], 0,
                                     max_msg_chars=100)
        ck("render_for_summary 单条裁剪保留头尾并标注省略",
           "HEAD" in _rs and "TAIL" in _rs and "…" in _rs and len(_rs) < 350,
           repr(_rs)[:180])
    finally:
        for k, v in _env_save.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ─────────────────────────── 4. render_for_summary 保留 assistant 正文 ───────────────────────────
    print("=== 4. render_for_summary 保留 tool_calls assistant 正文 ===")
    _am = [{"role": "assistant", "content": "PREAMBLE-PLAN",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "list_dir", "arguments": "{}"}}]}]
    _rsum = msg.render_for_summary(_am, 0)
    ck("assistant 同时有 content+tool_calls：两者都输出且正文在前",
       "[assistant] PREAMBLE-PLAN" in _rsum
       and "[assistant → 工具调用]" in _rsum
       and _rsum.index("PREAMBLE-PLAN") < _rsum.index("[assistant → 工具调用]"),
       repr(_rsum)[:220])
    _am2 = [{"role": "assistant", "content": None,
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "list_dir", "arguments": "{}"}}]}]
    _rsum2 = msg.render_for_summary(_am2, 0)
    ck("assistant 无正文时保持旧格式(不出现空 [assistant] 行)",
       _rsum2.startswith("[assistant → 工具调用]") and "[assistant] " not in _rsum2,
       repr(_rsum2))

    # ─────────────────────────── 5. token-aware 尾部 ───────────────────────────
    print("=== 5. token-aware 尾部裁剪 ===")
    _te = {k: os.environ.get(k) for k in ("KEEP_MSGS", "COMPACT_TAIL_MAX_TOKENS")}
    try:
        os.environ["KEEP_MSGS"] = "5"
        os.environ["COMPACT_TAIL_MAX_TOKENS"] = "50"
        CR.summarize = lambda text: "SUM-TAIL"
        _m = [{"role": "system", "content": "S"}] + [
            {"role": "user" if i % 2 == 0 else "assistant", "content": "m%d" % i}
            for i in range(12)]
        _m[10]["content"] = "HUGE" * 4000        # 尾部巨型消息
        _m.append({"role": "user", "content": "CURRENT-USER"})
        _st = sess_from(_m, token_threshold=100000)
        CR.compact(_st, auto=True)
        _o = json.loads(_st.messages_json)
        _tail = _o[2:]   # system + 新摘要 + tail
        ck("巨型尾部消息触发收紧(压缩后尾条数 < KEEP_MSGS)",
           len(_tail) < 5 and _tail and _tail[-1].get("content") == "CURRENT-USER",
           repr([m.get("content", "")[:20] for m in _o])[:300])
        ck("token 裁剪不产生以 tool 开头的非法尾",
           bool(_tail) and _tail[0].get("role") != "tool", repr(_tail[:1]))

        # 工具调用组边界:裁剪时跳过整组 tool 消息,不把 tool 单独留在 tail 开头
        _tool_m = [{"role": "system", "content": "S"},
                   {"role": "user", "content": "old-u"},
                   {"role": "assistant", "content": "old-a"},
                   {"role": "user", "content": "old-u2"},
                   {"role": "assistant", "content": "old-a2"},
                   {"role": "assistant", "content": None, "tool_calls": [
                       {"id": "t1", "type": "function",
                        "function": {"name": "list_dir", "arguments": "{}"}}]},
                   {"role": "tool", "content": "HUGE" * 3000, "tool_call_id": "t1"},
                   {"role": "user", "content": "CURRENT-2"}]
        os.environ["KEEP_MSGS"] = "4"
        _st2 = sess_from(_tool_m, token_threshold=100000)
        CR.compact(_st2, auto=True)
        _o2 = json.loads(_st2.messages_json)
        _tail2 = _o2[2:]
        ck("工具组尾部裁剪不拆散 assistant/tool 配对且保留当前 user",
           _tail2 and _tail2[-1].get("content") == "CURRENT-2"
           and all(m.get("role") != "tool" for m in _tail2)
           and not any(m.get("content") == "HUGE" * 3000 for m in _tail2),
           repr([(m.get("role"), (m.get("content") or "")[:12]) for m in _o2])[:300])
    finally:
        for k, v in _te.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ─────────────────────────── 6. COMPACT_MAX_PER_TURN ───────────────────────────
    print("=== 6. COMPACT_MAX_PER_TURN 每轮压缩次数上限 ===")
    _orig_compact = CR.compact
    _ce = {k: os.environ.get(k) for k in ("COMPACT_MAX_PER_TURN", "WCHAT_LAST_PROMPT_TOKENS")}
    try:
        os.environ["COMPACT_MAX_PER_TURN"] = "1"
        _hits = {"n": 0}
        CR.compact = lambda sess, **kw: (_hits.__setitem__("n", _hits["n"] + 1)
                                         or (False, 0, 0, 0))
        _s6 = sess_from([{"role": "system", "content": "S"}], token_threshold=10)
        _n6 = {"n": 0}
        def _llm6(msgs):
            _n6["n"] += 1
            os.environ["WCHAT_LAST_PROMPT_TOKENS"] = str(100 + _n6["n"])
            if _n6["n"] < 3:
                return ("", [{"id": "t%d" % _n6["n"], "name": "list_dir",
                              "arguments": "{}"}], None)
            return ("DONE6", [], None)
        _r6 = S.orchestrate(_s6, "Q6", _llm6, lambda n, a: "OUT", max_rounds=5)
        ck("COMPACT_MAX_PER_TURN=1 时同轮最多自动压缩 1 次",
           _r6 == "DONE6" and _hits["n"] == 1, repr((_r6, _hits["n"])))
    finally:
        CR.compact = _orig_compact
        for k, v in _ce.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        os.environ.pop("WCHAT_LAST_PROMPT_TOKENS", None)

    # ─────────────────────────── 7. overflow 粗算 + 下划线错误码 ───────────────────────────
    print("=== 7. overflow 粗算含 tools schema + 错误码 ===")
    ck("overflow_kind 识别 context_length_exceeded",
       compaction.overflow_kind("context_length_exceeded") == "sig",
       compaction.overflow_kind("context_length_exceeded"))
    _small = [{"role": "user", "content": "x"}]
    _base_est = len(json.dumps(_small, ensure_ascii=False).encode("utf-8")) * 2 // 5
    _est_with_tools = looputil.estimate_request_tokens(_small)
    ck("estimate_request_tokens 计入 tools schema(大于纯 messages 估算)",
       _est_with_tools > _base_est, repr((_base_est, _est_with_tools)))
    _ok_orig = compaction.overflow_kind
    _seen_est = {}
    def _spy_ok(err, est=0, gate=0):
        _seen_est["est"] = est
        return "none"
    compaction.overflow_kind = _spy_ok
    try:
        class _RS(object):
            messages_json = json.dumps(_small, ensure_ascii=False)
            _retry_done = False
            token_threshold = 0
            ctx_overflow_gate = 100000
        cli._retry_after_compact(_RS(), _small, "Connection error.")
    finally:
        compaction.overflow_kind = _ok_orig
    ck("_retry_after_compact 传给 overflow_kind 的 est 含 tools schema",
       _seen_est.get("est") == _est_with_tools
       and _seen_est.get("est", 0) > _base_est, repr((_seen_est, _base_est)))

    # ─────────────────────────── 8. summarize reasoning fallback + timeout ───────────────────────────
    print("=== 8. summarize reasoning_content 回退 + timeout 透传 ===")
    CR.summarize = _orig_summarize
    _orig_ns = cli._nonstream_msg
    _old_ct = os.environ.get("COMPACT_TIMEOUT")
    _cap = {}
    def _fake_ns(*a, **kw):
        _cap.update(kw)
        return SimpleNamespace(content="", reasoning_content="THINK-FALLBACK")
    try:
        os.environ["COMPACT_TIMEOUT"] = "7"
        cli._nonstream_msg = _fake_ns
        _s8 = CR.summarize("hello")
        ck("content 为空时回退 reasoning_content",
           _s8 == "THINK-FALLBACK", repr(_s8))
        ck("COMPACT_TIMEOUT 透传给 _nonstream_msg",
           _cap.get("timeout") == 7.0 and _cap.get("source") == "compact",
           repr(_cap))
    finally:
        cli._nonstream_msg = _orig_ns
        if _old_ct is None:
            os.environ.pop("COMPACT_TIMEOUT", None)
        else:
            os.environ["COMPACT_TIMEOUT"] = _old_ct
finally:
    CR.summarize = _orig_summarize

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)
