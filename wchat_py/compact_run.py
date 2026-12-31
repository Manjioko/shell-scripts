#!/usr/bin/env python3
"""上下文压缩的“网络 + 布局”编排(纯布局在 compaction.py)。

对应 master compact_messages: 摘要走 flash 非流式; 失败也走 apply(硬截断,保旧摘要)。
补充:摘要输入分块/单条裁剪/摘要长度上限;pinmax 合并失败保旧摘要;尾部 token 预算。
"""
import json
import os

SUMMARY_PREFIX = "【历史对话摘要】"
COMPACT_SYS = (
    "你是对话历史压缩助手。任务:把用户提供的旧对话记录压缩成一段精炼的摘要,"
    "替代原始记录用于后续继续对话。要求:1. 保留用户的整体目标与意图、关键决策与结论、"
    "已执行的命令及其重要结果、出现的错误与最终修复方式、涉及的重要文件路径、"
    "用户的个人偏好与约束;2. 丢弃客套话、重复内容与冗长的命令输出;"
    "3. 用中文输出,不超过 500 字,只输出摘要正文,不要任何前缀或解释。"
)

_SUMMARY_MAX_CHARS_DEFAULT = 2000
_SUMMARY_CHUNK_CHARS_DEFAULT = 16000
_SUMMARY_MSG_MAX_CHARS_DEFAULT = 20000


def _pos_int(name, default):
    try:
        v = int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        v = default
    return v if v > 0 else default


def _clip_middle(text, maxc):
    """摘要/单条文本裁剪:保留头尾，避免只留开头丢掉结论/错误。"""
    s = str(text or "")
    if maxc <= 0 or len(s) <= maxc:
        return s
    if maxc <= 2:
        return s[:maxc]
    head = int((maxc - 1) * 0.8)
    tail = maxc - 1 - head
    return s[:head] + "…" + (s[-tail:] if tail > 0 else "")


def _content_text(m):
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(p.get("text", "") for p in c
                         if isinstance(p, dict) and p.get("type") == "text")
    return ""


def summarize(text):
    """非流式摘要调用。失败返回空串（调用方走硬截断兜底）。

    - `COMPACT_TIMEOUT` 传给 SDK,避免摘要请求长时间挂起；
    - content 为空时回退 reasoning_content(思考型模型可能只填后者)。
    """
    from wchat_py.cli import _nonstream_msg
    try:
        try:
            _to = float(os.environ.get("COMPACT_TIMEOUT") or 120)
        except (TypeError, ValueError):
            _to = 120.0
        msg = _nonstream_msg([{"role": "system", "content": COMPACT_SYS},
                              {"role": "user", "content": text}],
                             os.environ.get("FLASH_MODEL", ""), source="compact",
                             timeout=(_to if _to > 0 else None))
        txt = getattr(msg, "content", "") or ""
        if not str(txt).strip():
            extra = getattr(msg, "model_extra", None) or {}
            alt = getattr(msg, "reasoning_content", None) or extra.get("reasoning_content") or ""
            txt = alt if str(alt).strip() else ""
        return str(txt)
    except Exception:
        return ""


def summarize_chunked(text):
    """长历史分块摘要 + 合并；最终摘要按 SUMMARY_MAX_CHARS 强制裁剪。

    `summarize(text)` 保持单参接口（测试/调用方可打桩）；短文本只调用一次，行为与旧版一致。
    任一分段摘要失败返回空串，由 compact() 走“保留旧摘要 + 硬截断并告警”的安全路径。
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    maxc = _pos_int("SUMMARY_MAX_CHARS", _SUMMARY_MAX_CHARS_DEFAULT)
    chunk = _pos_int("SUMMARY_CHUNK_CHARS", _SUMMARY_CHUNK_CHARS_DEFAULT)
    if len(raw) <= chunk:
        return _clip_middle(summarize(raw), maxc)
    pieces = [raw[i:i + chunk] for i in range(0, len(raw), chunk)]
    parts = []
    for idx, piece in enumerate(pieces, 1):
        r = summarize("(历史分段 %d/%d:只摘录本段中与后续任务有关的用户目标/结论/"
                      "命令结果/文件路径/错误/偏好)\n%s" % (idx, len(pieces), piece))
        if not str(r or "").strip():
            return ""
        parts.append(str(r).strip())
    merged = "\n\n".join("[段%d] %s" % (i, p) for i, p in enumerate(parts, 1))
    if len(parts) > 1:
        comb = summarize("以下是同一段历史对话的分段摘要,请合并为一条最终摘要"
                         "(不丢关键决策/文件路径/错误修复/用户偏好,不超过500字):\n\n"
                         + merged)
        if str(comb or "").strip():
            merged = str(comb).strip()
    return _clip_middle(merged, maxc)


def _est_tokens(obj):
    try:
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8")) * 2 // 5
    except Exception:
        return 0


def _tail_token_budget(sess):
    v = os.environ.get("COMPACT_TAIL_MAX_TOKENS")
    if v not in (None, ""):
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            pass
    try:
        th = int(getattr(sess, "token_threshold", 0) or os.environ.get("TOKEN_THRESHOLD") or 0)
    except (TypeError, ValueError):
        th = 0
    if th <= 0:
        return 0
    # 压缩后尾部目标最多占触发阈值的 20%(下限 4000 tokens,避免小阈值/case 误伤普通对话)
    return max(4000, th // 5)


def _trim_tail_for_budget(msgs, cut, budget):
    """若尾部超过 token 预算,把 cut 前移(把最旧的尾部消息也纳入摘要)。

    cut 只能落到非 tool 消息上,且至少保留最后一条消息(当前用户输入/最终工具结果组),
    绝不产生以 tool 开头的非法 tail。
    """
    if budget <= 0:
        return cut
    total = len(msgs)
    if cut <= 0 or cut >= total:
        return cut
    toks = [_est_tokens(m) for m in msgs]
    tail = sum(toks[cut:])
    while tail > budget and cut < total - 1:
        nxt = cut + 1
        while nxt < total and isinstance(msgs[nxt], dict) and msgs[nxt].get("role") == "tool":
            nxt += 1
        if nxt >= total:
            break
        tail -= sum(toks[cut:nxt])
        cut = nxt
    return cut


def compact(sess, auto=False):
    """压缩 sess.messages_json。返回 (changed, total, pin, keep)。"""
    from wchat_py import compaction
    try:
        from wchat_py import msg as msgmod
    except ImportError as _e:
        # 打包缺陷的真实形状:0.2.1 的 tarball 里少了 wchat_py/msg.py
        # (Homebrew 装的目录同样没有),于是 /compact 只会得到一句
        # "压缩失败: cannot import name 'msg'",看不出缺文件。
        # 安装损坏不该伪装成压缩失败:说清楚缺什么、怎么修,并且不改动 messages。
        print("❌ 压缩不可用:安装缺少 wchat_py/msg.py(%s)。"
              "这是安装包不完整,不是上下文问题。修:brew reinstall wchat" % _e, flush=True)
        return False, 0, 0, 0
    try:
        msgs = json.loads(sess.messages_json or "[]")
    except ValueError:
        return False, 0, 0, 0
    if not isinstance(msgs, list):
        return False, 0, 0, 0
    total = len(msgs)
    try:
        keep = int(os.environ.get("KEEP_MSGS") or 16)
    except (TypeError, ValueError):
        keep = 16
    if keep < 1:
        keep = 1
    if total <= keep + 1:
        if not auto:
            print("消息数量未达到压缩门槛(当前 %d 条)" % total, flush=True)
        return False, total, 0, keep
    cut = total - keep
    while cut > 1 and cut < total and isinstance(msgs[cut], dict) \
            and msgs[cut].get("role") == "tool":
        cut -= 1
    if cut <= 1:
        if not auto:
            print("消息数量未达到压缩门槛(当前 %d 条)" % total, flush=True)
        return False, total, 0, keep
    pin = 0
    for m in msgs[1:]:
        if _content_text(m).startswith(SUMMARY_PREFIX):
            pin += 1
        else:
            break
    old_pin = pin
    try:
        pinmax = int(os.environ.get("SUMMARY_PIN_MAX") or 4)
    except (TypeError, ValueError):
        pinmax = 4
    merge_pin = False
    if pinmax > 0 and pin >= pinmax:
        print("📦 旧摘要已攒到 %d 条(上限 %d),本次合并重写一次——"
              "这种有损合并每 %d 次压缩才发生一次" % (pin, pinmax, pinmax), flush=True)
        merge_pin = True
        start = 1
        # 合并旧摘要时 cut 必须越过全部旧摘要;否则它们会留在 tail 里,
        # 新摘要之外又保留 2..N 条旧摘要(实测 KEEP_MSGS 较大时发生)。
        cut = max(cut, 1 + pin)
    else:
        start = 1 + pin
    if cut <= start:
        if not auto:
            print("📦 除 %d 条已锁定摘要外没有新内容可压缩,跳过本次" % pin, flush=True)
        return False, total, old_pin, keep
    # 尾部 token 预算：按条数保留可能留下巨型工具输出，导致压缩后仍超阈值/重复压缩。
    cut = _trim_tail_for_budget(msgs, cut, _tail_token_budget(sess))
    if cut <= start:
        if not auto:
            print("📦 除 %d 条已锁定摘要外没有新内容可压缩,跳过本次" % pin, flush=True)
        return False, total, old_pin, keep
    try:
        text = msgmod.render_for_summary(
            msgs, start, cut,
            max_msg_chars=_pos_int("SUMMARY_MSG_MAX_CHARS", _SUMMARY_MSG_MAX_CHARS_DEFAULT))
    except Exception:
        text = ""
    if auto:
        print("📦 上下文 %s tokens 已超阈值 %s,正在自动压缩历史…"
              % (getattr(sess, "last_prompt_tokens", 0) or
                 os.environ.get("WCHAT_LAST_PROMPT_TOKENS", "?"),
                 getattr(sess, "token_threshold", 0) or
                 os.environ.get("TOKEN_THRESHOLD", "?")), flush=True)
    else:
        print("📦 正在压缩历史…(当前 %s tokens,阈值 %s)"
              % (getattr(sess, "last_prompt_tokens", 0) or
                 os.environ.get("WCHAT_LAST_PROMPT_TOKENS", "0") or "0",
                 getattr(sess, "token_threshold", 0) or
                 os.environ.get("TOKEN_THRESHOLD", "0")), flush=True)
    summary = summarize_chunked(text)
    # 合并摘要(merge_pin)时只有在新摘要非空时才丢弃旧摘要；摘要失败必须保留原 pin,
    # 否则 pinmax 触发的“合并重写”在失败路径会把所有旧摘要丢光。
    if summary:
        apply_pin = 0 if merge_pin else old_pin
    else:
        apply_pin = old_pin
    new_json = compaction.apply(json.dumps(msgs, ensure_ascii=False), apply_pin, summary,
                                cut, SUMMARY_PREFIX)
    if new_json == (sess.messages_json or ""):
        if not auto:
            print("压缩失败且没有可截断的内容(历史未改变)", flush=True)
        return False, total, apply_pin, keep
    sess.messages_json = new_json
    # 压缩会把带图消息换成摘要:账本必须同步对账,否则会对模型说
    # "见引用号 X 所在的那条消息"——而那条消息已经不存在了。
    try:
        from wchat_py import imgstate as _ist
        _gone = _ist.prune_to_history(new_json)
        if _gone:
            print(" ♻ 压缩后有 %d 张图片已不在历史里,对应引用已标记回收" % len(_gone),
                  flush=True)
    except Exception:
        pass
    try:
        sess.msg_count = len(json.loads(new_json))
    except ValueError:
        pass
    sess.last_prompt_tokens = 0
    os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "0"
    kept_tail = max(0, total - cut)
    if summary:
        if merge_pin:
            print("✅ 压缩完成:%d 条消息 → 旧摘要已合并进新摘要(1 条) + 最近 %d 条原文"
                  % (total, kept_tail), flush=True)
        else:
            print("✅ 压缩完成:%d 条消息 → 保留 %d 条旧摘要 + 1 条新摘要 + 最近 %d 条原文"
                  % (total, apply_pin, kept_tail), flush=True)
    else:
        print("⚠️  压缩失败(网络/接口错误),已回退:保留 system + %d 条旧摘要 + 最近 %d 条原文"
              % (apply_pin, kept_tail), flush=True)
    return True, total, apply_pin, keep
