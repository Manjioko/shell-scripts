#!/usr/bin/env python3
"""图片引用账本:一次会话里哪张图已经挂进上下文、引用号是什么、回收了没有。

`cli._call_llm`(把 ref→url 映射写进请求)、`toolrun._run_tool`(read_image 去重/重挂)、
`session.refresh_usage`(活图计数)与 `compact_run.compact`(压缩后对账)都要读写同一份账本,
所以它必须有一个**单一归属**,不能继续挂在 `cli` 的模块全局里。

⚠ 账本用**原地修改**(`dict[...] = ` / `.clear()` / `list[0] = `)而不是重新绑定:
两个模块各自 `from ... import _IMG_REFS` 拿到的是同一个对象,原地改两边都看得见;
一旦某处写成 `_IMG_REFS = {}`,那一处就与另一处**永久分叉**,而且不报错。

## 三条不变量(见 docs/img-cache-policy.md §一,改这里之前先读)

- **I2 旧号绝不复活**:重新挂载一张图必须发**新号**。同一个 ref 出现在多条历史消息里时,
  每条都会各展开一份图 —— 这是 Python 版曾经 6 轮变 6 份的直接原因。
- **回收必须真的回收**:`gone=True` 之外还要把 `_IMG_URLS[ref]` **删掉**。
  `cli._call_llm` 用 `_IMG_URLS` 全量建 ref_map,url 还在 = 下游 `request.expand_refs`
  永远判"活着",回收分支是死代码。
- **账本要跟着历史走**:压缩会把带图消息裁掉,账本必须同步(drop),否则会对模型说
  "见引用号 X 所在的那条消息"——而那条消息已经不存在了。

## 去重键 = 内容指纹(不是路径)

键是 `sha256(文件字节) + ":" + 交付边长档`。用路径做键有两个已实测的错法:
同路径换了内容(改图稿/重新导出)会被去重墙挡住,模型永远看到旧图且**不报错**;
而"相对/绝对/软链同一文件"由 sha256 天然覆盖,不需要再做 realpath 归一。
带上边长档是因为文档 §三:驻留的那张可能是缩小版,模型这次要的可能是全分辨率那张。
"""
import hashlib
import os
import re


# `[[IMGREF:x]]` —— 与 request.py 同一个形状(那边负责展开,这边负责认领历史遗留)
_REF_RE = re.compile(r"\[\[IMGREF:([A-Za-z0-9_]+)\]\]")


# 内容指纹 -> 状态 dict
#   id      自增序号(回收排序用:越小越旧)
#   ref     引用号(出现在 messages 的 [[IMGREF:ref]] 里)
#   gone    是否已回收(回收后 ref 不参与去重命中,也不进 ref_map)
#   recheck 是否已经"提醒过一次"(两次原则:第二次才真重挂)
#   side    交付件的最大边长(像素,算 token 用)
#   src     来源:"tool"(模型 read_image) / "user"(用户粘贴)。回收时 tool 先踢
#   path    原文件路径(给用户/模型指认用,不参与去重)
_IMG_REFS = {}

# ref -> data URL。**只放活着的**;回收即删(见 I2/回收不变量)。
_IMG_URLS = {}

# 自增序号。用 list 是为了两模块原地可见。
_IMG_SEQ = [0]

# 已回收过的引用号(永不复用)。**单独记**的理由:重挂会覆盖同一内容键的状态,
# 旧 ref 于是从 `_IMG_REFS` 里消失 —— 但历史消息里还留着它的标记,
# ref_map 必须仍能为它给出"url 空串",否则字面量 [[IMGREF:x]] 会漏进 prompt。
_IMG_GONE = set()


def env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


_env_int = env_int


def content_fp(path, limit):
    """去重键 = 文件内容 sha256 + 交付边长档。

    只在**授权检查之后**调用:哈希本身就是一次完整的内容读取,把它挪到授权前面
    等于给未授权路径放水(见 docs §十四 末尾那条)。
    """
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        # 读不到就不去重(宁可多挂一份,也不要误判"已在上下文")
        return "unreadable:%s:%s" % (os.path.realpath(path), limit)
    return "%s:%s" % (h.hexdigest(), limit)


def est_tokens(side):
    """按面积估算一张图的 token 数。约 1 token / 1000 px²,封顶 IMG_TOKENS_CAP。

    与 docs §四 同一把尺:2048px → min(2500, 4.19MP×1000) ≈ 2500。
    单价默认 1000/MP,可用 IMG_TOKENS_PER_MEGAPIXEL 覆盖(不同端点差约 4 倍)。
    """
    try:
        side = int(side or 0)
    except (TypeError, ValueError):
        return 0
    if side <= 0:
        return 0
    per = _env_int("IMG_TOKENS_PER_MEGAPIXEL", 1000)
    cap = _env_int("IMG_TOKENS_CAP", 2500)
    tok = int(round(float(side) * float(side) / 1e6 * per))
    if cap > 0 and tok > cap:
        tok = cap
    return tok


def new_state(src="tool", path=""):
    """发一个新引用号的空状态(I2:重挂绝不复用旧号)。"""
    _IMG_SEQ[0] += 1
    return {"id": _IMG_SEQ[0], "ref": "r%d%d" % (_IMG_SEQ[0], os.getpid()),
            "gone": False, "recheck": False, "side": 0, "src": src,
            "path": os.path.realpath(path) if path else ""}


def new_ref():
    """只取新引用号(不要状态时用)。"""
    return new_state()["ref"]


def put_state(fp, st):
    """把状态挂进账本。**键 = `fp|ref`**,不是裸 fp —— 同一张内容可以被挂多份
    (用户把同一张图粘两次本该各挂一份,见 docs §三 M1 那条"首档照旧每次挂"),
    裸 fp 做键会让后一次覆盖前一次,前一份的 ref 就从账本里消失 → 永远回收不到 = 泄漏。
    """
    st["fp"] = fp
    _IMG_REFS["%s|%s" % (fp, st.get("ref"))] = st
    return st


def drop_state(st):
    for k, v in list(_IMG_REFS.items()):
        if v is st:
            _IMG_REFS.pop(k, None)
            return True
    return False


def find_live(fp):
    """找这张内容当前活着的那一份(去重命中用);没有则 None。"""
    for st in _IMG_REFS.values():
        if st.get("fp") == fp and not st.get("gone") and st.get("ref") in _IMG_URLS:
            return st
    return None


def register_image_url(path, url, side=0, src="tool"):
    """登记一张待挂载图片,返回引用号(供 messages 里存 [[IMGREF:id]])。

    用户粘贴走 `src="user"`(session.orchestrate 调用);模型 read_image 走 `src="tool"`。
    """
    st = new_state(src, path)
    st["side"] = side or 0
    _IMG_URLS[st["ref"]] = url
    try:
        put_state(content_fp(path, side or 0), st)
    except Exception:
        pass
    return st["ref"]


def drop_ref(ref, why=""):
    """真回收:删 url + 置 gone。返回是否确实丢了一张活图。

    **两个动作缺一不可**。只置 gone(旧 Python 版)会让 `cli._call_llm` 建出的 ref_map
    仍然带 url ⇒ 旧消息里的标记继续展开成图片 ⇒ 越回收越多。
    """
    if not ref:
        return False
    _IMG_GONE.add(ref)
    _IMG_URLS.pop(ref, None)
    hit = False
    for st in _IMG_REFS.values():
        if st.get("ref") == ref:
            if not st.get("gone"):
                hit = True
            st["gone"] = True
    return hit


def live_items():
    """[(fp, st)] —— 只包含真正会进请求的图(url 在、没 gone)。"""
    out = []
    for fp, st in _IMG_REFS.items():
        if st.get("gone"):
            continue
        if st.get("ref") not in _IMG_URLS:
            continue
        out.append((fp, st))
    return out


def live_stats():
    """(张数, 估算 token, base64 字节) —— 与请求里真实展开量同源。"""
    items = live_items()
    toks = sum(est_tokens(st.get("side") or 0) for _, st in items)
    byts = sum(len(_IMG_URLS.get(st.get("ref"), "")) for _, st in items)
    return len(items), toks, byts


def reclaim(reason="budget", force=False):
    """预算化回收:超预算/超字节就一次降到低水位(滞回),至少留 IMG_LIVE_KEEP_MIN 张。

    只在**轮边界**或**压缩后**调用 —— 轮内回收会让本轮后面的请求反复断前缀缓存
    (docs §三 M2:"轮内不回收")。

    `force=False` 时预算关闭(IMG_LIVE_BUDGET_TOKENS=0)直接返回,保留回退旧行为的能力。
    返回被回收的 ref 列表。
    """
    if not force and _env_int("IMG_LIVE_BUDGET_TOKENS", 6000) <= 0:
        return []
    budget = _env_int("IMG_LIVE_BUDGET_TOKENS", 6000)
    floor = _env_int("IMG_LIVE_FLOOR_TOKENS", 3600)
    max_bytes = _env_int("IMG_LIVE_MAX_BYTES", 12 * 1024 * 1024)
    keep_min = max(0, _env_int("IMG_LIVE_KEEP_MIN", 1))

    items = live_items()
    if not items:
        return []
    toks = sum(est_tokens(st.get("side") or 0) for _, st in items)
    byts = sum(len(_IMG_URLS.get(st.get("ref"), "")) for _, st in items)
    if not force and toks <= budget and byts <= max_bytes:
        return []

    # 来源分级:模型自己读的先踢,用户亲手粘的后踢;同级按 id(旧)先。
    # 不能按纯年龄:用户粘贴的图在轮次里最先挂载,纯年龄序永远先踢它(docs §十六 F-2)。
    items.sort(key=lambda kv: (0 if kv[1].get("src") == "tool" else 1,
                               kv[1].get("id") or 0))
    dropped = []
    remain = len(items)
    for _fp, st in items:
        if remain <= keep_min:
            break
        if not force and toks <= floor and byts <= max_bytes:
            break
        ref = st.get("ref")
        cost = est_tokens(st.get("side") or 0)
        nbytes = len(_IMG_URLS.get(ref, ""))
        if drop_ref(ref, reason):
            dropped.append(ref)
            toks -= cost
            byts -= nbytes
            remain -= 1
    return dropped


def prune_to_history(messages_json):
    """压缩后对账:历史里已经不再引用的活图,标 gone + 删 url。

    不做这件事的后果(已实测):压缩把带图那条消息换成摘要,账本仍说
    "已在上下文(见引用号 X 所在的那条消息)",而那条消息已经不存在了 ——
    模型被指去看一个空引用,还会因为现在时断言误以为看得见。
    """
    try:
        txt = messages_json if isinstance(messages_json, str) else ""
        if txt and "IMGREF" not in txt:
            # 没有标记时不必逐条比对:所有活图都已不在历史里
            pass
    except Exception:
        txt = ""
    dropped = []
    for st in list(_IMG_REFS.values()):
        if st.get("gone"):
            continue
        ref = st.get("ref")
        if not ref:
            continue
        if ("[[IMGREF:%s]]" % ref) not in txt:
            if drop_ref(ref, "compaction"):
                dropped.append(ref)
    return dropped


def live_image_part_count(messages):
    """按**真实展开**数 image 部件(替代按 ref 去重的那种失真口径)。

    `-u` 曾用 `len(set(re.findall(IMGREF)))`,同一 ref 出现在 6 条消息里也只算 1 张,
    而请求里是 6 个部件 —— 用户拿它当"硬证据"对质必然被误导。
    """
    from . import request as _req
    if not _IMG_URLS:
        return 0
    try:
        return _req.image_parts(_req.expand_refs(messages, ref_map(), "", ""))
    except Exception:
        return 0


def ref_map():
    """ref -> `{"url": ...}`(给 `request.expand_refs` 展开用)。

    已回收的 ref **保留键、url 置空串**:下游靠这个空值走"已回收"文本分支。
    若整个键消失,历史里的 `[[IMGREF:x]]` 会以**字面量**漏进 prompt —— 模型会看到
    一串没有意义的标记(比"图没了"更糟:它不知道那是什么)。
    """
    out = {ref: {"url": url} for ref, url in _IMG_URLS.items()}
    for st in _IMG_REFS.values():
        ref = st.get("ref")
        if ref and ref not in out:
            out[ref] = {"url": ""}
    for ref in _IMG_GONE:
        if ref not in out:
            out[ref] = {"url": ""}
    return out


GONE_PRE = "[图片已回收]"
GONE_HINT = "需要时重新调用 read_image 重看"


def write_ref_map_file():
    """把 ref_map 落成临时 JSON(供 `_run.py llm stream` 子进程展开);无图时返回 None。

    收在这里而不是 cli:`cli.py` 有行数上限(上帝模块禁令,见 layout_test)。
    """
    rmap = ref_map()
    if not rmap:
        return None
    import json
    import tempfile
    fd, path = tempfile.mkstemp(prefix="ct_refmap_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(rmap, fh)
    return path


def count_history_refs(messages):
    """历史里有多少处图片引用(去重后的 ref 数)。给 `/l` 加载时出声用。"""
    refs = set()
    if isinstance(messages, list):
        for m in messages:
            c = m.get("content") if isinstance(m, dict) else None
            texts = []
            if isinstance(c, str):
                texts.append(c)
            elif isinstance(c, list):
                for part in c:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        texts.append(part["text"])
            for t in texts:
                refs.update(_REF_RE.findall(t))
    return len(refs)


def adopt_history_refs(messages):
    """把历史里出现、但账本里不认识的 `[[IMGREF:x]]` 登记为"已回收"。

    **为什么必须在建体时做,而不是只在 `/l` 里做**:任何路径都可能把历史塞进
    session(交互 `/l`、TUI 载入、进程重启后恢复)。图本体是**进程内存里的 data URL**,
    历史文件只存 `[[IMGREF:x]]` 标记(存 base64 会让历史文件涨到几十 MB)。所以换了进程、
    或重置过账本,标记还在、url 必然没了。

    不登记会怎样(已实测):`ref_map()` 里没有这个键 → `expand_refs` 里 `known` 为空 →
    **原样返回**,于是 `看图 [[IMGREF:r116298]]` 这串**字面量直接发给模型**。模型看到
    一串无意义字符,既不知道那是图、也不知道怎么拿回来。

    登记之后:ref_map 给它空 url → `expand_refs` 走"已回收"文本分支 →
    模型看到「[图片已回收] 原文 需要时重新调用 read_image 重看」,而路径就写在上一条
    tool 结果里,它能自己重读。这是唯一诚实且可自愈的形状。

    只登记**账本里真没有**的:同进程内活着的图(`ref in _IMG_URLS`)绝不能被误标。
    """
    refs = set()
    if isinstance(messages, list):
        for m in messages:
            c = m.get("content") if isinstance(m, dict) else None
            texts = []
            if isinstance(c, str):
                texts.append(c)
            elif isinstance(c, list):
                for part in c:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        texts.append(part["text"])
            for t in texts:
                for ref in _REF_RE.findall(t):
                    refs.add(ref)
    adopted = []
    for ref in refs:
        if ref in _IMG_URLS or ref in _IMG_GONE:
            continue
        _IMG_GONE.add(ref)
        adopted.append(ref)
    return adopted


def attach_ref_map(req):
    """把 ref_map(含已回收 ref 的空 url)挂进请求体;返回临时文件路径或 None。

    收在这里而不是 cli:`cli.py` 有行数上限(上帝模块禁令,见 layout_test)。
    """
    # 先认领历史里"没有 url 的标记":否则它们会以字面量漏进 prompt(见 adopt_history_refs)
    try:
        adopt_history_refs(req.get("messages") or [])
    except Exception:
        pass
    path = write_ref_map_file()
    if path:
        req["ref_map_file"] = path
        req["gone_pre"] = GONE_PRE
        req["gone_hint"] = GONE_HINT
    return path


def reset_image_refs():
    """-n 新会话:历史被清空,图片引用登记也必须清零(否则首次读图会被误判"已在上下文")。"""
    _IMG_REFS.clear()
    _IMG_URLS.clear()
    _IMG_GONE.clear()
    _IMG_SEQ[0] = 0


# 兼容别名:历史上有代码(与测试)按 `_register_image_url` 这个名字取,实现只此一份。
_register_image_url = register_image_url
_reset_image_refs = reset_image_refs


def imgjson_parts(out):
    """解工具返回的 `IMGJSON:` 串 → (文本, [ref…]);不是这种返回则 None。

    **为什么要收成一个函数**:`cli.run_turn` 与 `session.orchestrate` 各有一份同样的
    解析逻辑(历史原因),加"一次返回多张图"(`refs`)时必然漏一处 —— 漏的那一处会把
    整个 IMGJSON 当普通文本塞给模型,图片永远不出现,而且不报错。与"三处必须同源"
    是同一条教训(见 mcp_boot._install_patches 的注释)。
    """
    if not isinstance(out, str) or not out.startswith("IMGJSON:"):
        return None
    import json as _json
    try:
        d = _json.loads(out[len("IMGJSON:"):])
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    refs = d.get("refs")
    if not isinstance(refs, list):
        refs = [d.get("ref")] if d.get("ref") else []
    refs = [r for r in refs if isinstance(r, str) and r]
    return (d.get("text") or "图片已读取"), refs


def with_markers(text, refs):
    """把引用号拼成正文里的 `[[IMGREF:…]]` 标记(下游 request.expand_refs 展开)。"""
    if not refs:
        return text
    return text + "\n" + "\n".join("[[IMGREF:%s]]" % r for r in refs)