#!/usr/bin/env python3
"""图片生命周期闸门:去重 / 真回收 / 新号 / 预算 / 字节护栏 / 压缩对账 / 口径。

为什么单独一道闸门:`py_img_test.sh` 只测了 `img.py` 的**纯函数**(reject_wording /
inline_sides),而 read_image 的去重→回收→展开这条链路、压缩与账本的一致性、`-u` 的
活图口径**一条断言都没有**。于是 Python 版出现过:同一张图 6 轮变 6 份、同路径换内容
被去重墙挡住、压缩后仍对模型说"见引用号 X 所在的那条消息"(消息已不存在)。

本闸门全部打在**真实入口**上(`toolrun._run_tool` / `imgstate` / `request.expand_refs`),
不测内部小函数,免得"绿是自证的"。末行 RESULT ...。

依赖:不依赖 Pillow/sips(用 zlib 手写 PNG),这样在系统 python3 下也跑得动。
"""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 本闸门**造图**不依赖 Pillow(手写 PNG),但 **H 节测 `region` 必须用 PIL** ——
# `_encode_variant` 的百分比裁剪只有 PIL 能做(sips 不做),没有 PIL 时它明确返回失败
# (产品行为正确)。裸 python3 没有 PIL、产品跑的 ~/.ct/venv 有 ⇒ 这里自举到有 PIL 的
# 解释器,否则 2 条红的是"环境缺依赖",看起来却像裁切坏了(2026-12 定位)。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _depboot import ensure_modules  # noqa: E402

ensure_modules(["PIL"], __file__)

from wchat_py import imgstate, request, toolrun  # noqa: E402

p = f = 0


def ck(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
        print("  ok   %s" % name)
    else:
        f += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


def make_png(path, w, h, rgb=(10, 20, 30)):
    """不依赖 Pillow 的 PNG 写入(纯色,便于算尺寸)。"""
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xffffffff)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def call(**kw):
    """走真实工具入口。返回 (文本, 捕获的屏幕输出)。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = toolrun._run_tool("read_image", json.dumps(kw, ensure_ascii=False))
    return out, buf.getvalue()


def parts_of(msgs):
    return request.image_parts(request.expand_refs(msgs, imgstate.ref_map(), "[已回收]", "重读"))


def setenv(**kw):
    old = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[str(k)] = str(v)
    return old


def restore(old):
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


WORK = tempfile.mkdtemp(prefix="ct_img_life_")
os.environ["WORK_ROOT"] = WORK
os.environ["AUTO"] = "1"
os.environ["WCHAT_AUTO"] = "1"        # 免交互确认
imgstate.reset_image_refs()

A = os.path.join(WORK, "a.png")
make_png(A, 900, 600, (30, 40, 50))

print("=== A 去重:同一张图第二次不重挂(刀2) ===")
r1, _ = call(path="a.png")
ck("首次返回 IMGJSON(真挂上)", r1.startswith("IMGJSON:"), r1[:60])
_ref1 = json.loads(r1[len("IMGJSON:"):])["ref"]
r2, out2 = call(path="a.png")
ck("第二次被去重挡回", "已经给过你" in r2 and not r2.startswith("IMGJSON:"), r2[:60])
ck("屏幕打了『未重复挂载』", "未重复挂载" in out2, out2.strip()[:60])
_msgs = [{"role": "user", "content": "看 [[IMGREF:%s]]" % _ref1}]
ck("请求里只有 1 个 image 部件", parts_of(_msgs) == 1, str(parts_of(_msgs)))

print("=== B 内容指纹:同路径换内容必须算新图 ===")
old_b = setenv()
try:
    imgstate.reset_image_refs()
    r1, _ = call(path="a.png")
    _rb1 = json.loads(r1[len("IMGJSON:"):])["ref"]
    make_png(A, 900, 600, (200, 20, 20))      # 同路径、同尺寸、内容不同
    r2, _ = call(path="a.png")
    ck("换图后不被去重墙挡住", r2.startswith("IMGJSON:"), r2[:80])
    _rb2 = json.loads(r2[len("IMGJSON:"):])["ref"] if r2.startswith("IMGJSON:") else "?"
    ck("换图后引用号是新号", _rb2 != _rb1, "%s vs %s" % (_rb1, _rb2))
finally:
    restore(old_b)
    make_png(A, 900, 600, (30, 40, 50))

print("=== C 两次原则:真回收 + 发新号 + 旧消息转文本(I2) ===")
old_c = setenv()
try:
    imgstate.reset_image_refs()
    r1, _ = call(path="a.png")
    ref_old = json.loads(r1[len("IMGJSON:"):])["ref"]
    call(path="a.png")                        # 第一次重读 → 挡回
    r3, out3 = call(path="a.png")             # 第二次 → 收回并重挂
    ck("两次原则触发重挂", r3.startswith("IMGJSON:"), r3[:60])
    ck("屏幕打了 ♻ 收回旧引用", "♻" in out3 and "两次原则" in out3, out3.strip()[:60])
    ref_new = json.loads(r3[len("IMGJSON:"):])["ref"]
    ck("重挂发的是新号(I2)", ref_new != ref_old, "%s vs %s" % (ref_old, ref_new))
    ck("旧号的 url 已被真删(不是只置 gone)",
       imgstate.ref_map().get(ref_old, {}).get("url") == "", str(imgstate.ref_map().get(ref_old)))
    msgs = [{"role": "user", "content": "旧 [[IMGREF:%s]]" % ref_old},
            {"role": "user", "content": "新 [[IMGREF:%s]]" % ref_new}]
    ck("旧消息不再展开图片(回收真的生效)", parts_of(msgs) == 1, str(parts_of(msgs)))
    expanded = request.expand_refs(msgs, imgstate.ref_map(), "[图片已回收]", "重读")
    ck("旧消息换成『已回收』文本,而不是原样留着",
       isinstance(expanded[0]["content"], str) and "已回收" in expanded[0]["content"],
       str(expanded[0]["content"])[:70])
    ck("prompt 里不漏出字面量 [[IMGREF:…]]",
       "[[IMGREF:" not in json.dumps(expanded, ensure_ascii=False))
finally:
    restore(old_c)

print("=== D 预算回收:tool 先踢 / user 后踢 / 留底 / 关预算可回退 ===")
old_d = setenv(IMG_LIVE_BUDGET_TOKENS=1000, IMG_LIVE_FLOOR_TOKENS=0,
               IMG_LIVE_KEEP_MIN=1, IMG_LIVE_MAX_BYTES=50 * 1024 * 1024,
               IMG_TOKENS_PER_MEGAPIXEL=1000, IMG_TOKENS_CAP=2500)
try:
    imgstate.reset_image_refs()
    call(path="a.png")                       # tool 来源(900px ≈ 810 token)
    # 登记一张 user 来源的图(用户粘贴走这条)
    u = os.path.join(WORK, "u.png")
    make_png(u, 900, 600, (5, 200, 5))
    imgstate.register_image_url(u, "data:image/png;base64,AAAA", 900, src="user")
    n0, t0, b0 = imgstate.live_stats()
    ck("回收前有 2 张", n0 == 2, str(n0))
    ck("估算 token 超预算(否则本组无效)", t0 > 1000, str(t0))
    dropped = imgstate.reclaim("budget")
    ck("回收到低水位(留 1 张)", len(imgstate.live_items()) == 1,
       str(len(imgstate.live_items())))
    ck("留下来的是用户粘的那张", imgstate.live_items()[0][1].get("src") == "user",
       str([s.get("src") for _, s in imgstate.live_items()]))
    ck("被踢的是 tool 来源", len(dropped) == 1 and
       all(st.get("src") == "tool" for st in imgstate._IMG_REFS.values()
           if st.get("ref") == dropped[0]), str(dropped))
    # 关预算 → 不再回收(回退旧行为)
    restore(setenv(IMG_LIVE_BUDGET_TOKENS=0))
    ck("预算=0 时 reclaim 不动手(可回退)", imgstate.reclaim("budget") == [])
finally:
    restore(old_d)

print("=== E 字节护栏:压不动就明确拒绝,不放超大图进请求 ===")
old_e = setenv(IMG_LIVE_MAX_BYTES=200, IMG_INLINE_MAX_SIDE=2048,
               IMG_INLINE_SHRINK="1", IMG_INLINE_SHRINK_LADDER="1536 1024 768")
try:
    imgstate.reset_image_refs()
    big = os.path.join(WORK, "big.png")
    make_png(big, 1200, 900, (100, 120, 140))
    r, _ = call(path="big.png")
    ck("压到最小档仍超上限 → 明确拒绝(点名旋钮)",
       r.startswith("错误") and "IMG_LIVE_MAX_BYTES" in r, r[:120])
    ck("拒绝时账本没留下幽灵活图", imgstate.live_stats()[0] == 0,
       str(imgstate.live_stats()))
finally:
    restore(old_e)

print("=== F 压缩对账:历史里没了就标回收(别让模型去看不存在的消息) ===")
old_f = setenv()
try:
    imgstate.reset_image_refs()
    r1, _ = call(path="a.png")
    ref1 = json.loads(r1[len("IMGJSON:"):])["ref"]
    with_marker = json.dumps([{"role": "user", "content": "看 [[IMGREF:%s]]" % ref1}],
                             ensure_ascii=False)
    without = json.dumps([{"role": "user", "content": "看一张图(已压成摘要)"}],
                         ensure_ascii=False)
    ck("历史还在时不误杀", imgstate.prune_to_history(with_marker) == [])
    ck("历史里没了 → 标回收", imgstate.prune_to_history(without) == [ref1])
    ck("回收后 url 真删", imgstate.ref_map().get(ref1, {}).get("url") == "")
finally:
    restore(old_f)

print("=== G -u 活图口径:数真实部件,不按 ref 去重(旧口径会骗人) ===")
old_g = setenv()
try:
    imgstate.reset_image_refs()
    call(path="a.png")
    ref = imgstate.live_items()[0][1]["ref"]
    leak = [{"role": "user", "content": "第1次 [[IMGREF:%s]]" % ref},
            {"role": "user", "content": "第2次 [[IMGREF:%s]]" % ref}]
    ck("同一 ref 出现在 2 条消息 → 计 2(不是 1)",
       imgstate.live_image_part_count(leak) == 2,
       str(imgstate.live_image_part_count(leak)))
finally:
    restore(old_g)

print("=== H 按用途选档:detail / max_side / region(P2) ===")
old_h = setenv(IMG_LIVE_MAX_BYTES=50 * 1024 * 1024)
try:
    imgstate.reset_image_refs()
    mid = os.path.join(WORK, "mid.png")
    make_png(mid, 1200, 800, (60, 70, 80))
    r, _ = call(path="mid.png", detail="low")
    ck("detail=low → 交付到 768px", "档位 768 px" in r, r[:80])
    r, _ = call(path="mid.png", max_side=512)
    ck("max_side=512 优先于 detail", "档位 512 px" in r, r[:80])
    r, out_h = call(path="mid.png", region=[0.0, 0.0, 0.5, 0.5])
    ck("region 左上四分之一 → 600x400", "600x400" in out_h, out_h.strip()[:120])
    ck("三种档位各自独立去重(不互相命中)",
       imgstate.live_stats()[0] == 3, str(imgstate.live_stats()))
finally:
    restore(old_h)

print("=== I 工具描述不再教模型编瞎话 ===")
try:
    spec = json.load(open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "wchat_py", "tools_spec.json"), encoding="utf-8"))
    desc = ""
    for t in spec:
        if t.get("function", {}).get("name") == "read_image":
            desc = t["function"]["description"]
    ck("不再出现死文案『原图已移除』", "原图已移除" not in desc)
    ck("不再承诺未实现的『自动退回文字转述』", "自动退回文字转述" not in desc)
    ck("写明预算管理(已实现)", "预算" in desc)
    ck("写明可按用途选档", "detail" in desc or "按用途" in desc)
except Exception as _e:
    ck("读取 tools_spec", False, str(_e))

print("=== J 同一张图挂两份:账本不许互相覆盖(否则后一份让前一份永远回收不到) ===")
old_j = setenv(IMG_LIVE_BUDGET_TOKENS=6000, IMG_LIVE_KEEP_MIN=0)
try:
    imgstate.reset_image_refs()
    ref_a = imgstate.register_image_url(A, "data:image/png;base64,AAA", 900, src="user")
    ref_b = imgstate.register_image_url(A, "data:image/png;base64,BBB", 900, src="user")
    ck("两次登记 → 两份独立引用号", ref_a != ref_b, "%s / %s" % (ref_a, ref_b))
    ck("两份都在活图里(没被覆盖)", imgstate.live_stats()[0] == 2,
       str(imgstate.live_stats()))
    dropped = imgstate.reclaim("budget", force=True)
    ck("强制回收到 0 → 两份都能被回收(前一份不是幽灵)",
       imgstate.live_stats()[0] == 0 and len(dropped) == 2, str(dropped))
finally:
    restore(old_j)

print("=== K 轮边界钩子:orchestrate 开始时按预算回收(轮内不回收) ===")
old_k = setenv(IMG_LIVE_BUDGET_TOKENS=1000, IMG_LIVE_FLOOR_TOKENS=0,
               IMG_LIVE_KEEP_MIN=1, IMG_LIVE_MAX_BYTES=50 * 1024 * 1024,
               WCHAT_LAST_PROMPT_TOKENS="0", TOKEN_THRESHOLD="999999")
try:
    from wchat_py import session as _sess
    imgstate.reset_image_refs()
    call(path="a.png")                      # tool 来源,约 810 token
    _u2 = os.path.join(WORK, "u2.png")
    make_png(_u2, 900, 600, (9, 9, 200))
    imgstate.register_image_url(_u2, "data:image/png;base64,CCCC", 900, src="user")
    ck("轮前 2 张活图", imgstate.live_stats()[0] == 2, str(imgstate.live_stats()))
    _s = _sess.Session()
    _s.messages_json = json.dumps([{"role": "user", "content": "hi"}], ensure_ascii=False)
    _s.msg_count = 1
    _buf = io.StringIO()

    def _llm(msgs):
        return "最终回答", [], None

    with contextlib.redirect_stdout(_buf):
        _sess.orchestrate(_s, "继续", _llm, lambda *a, **k: "noop")
    _out = _buf.getvalue()
    ck("轮边界真的回收了(降到 1 张)", imgstate.live_stats()[0] == 1,
       str(imgstate.live_stats()))
    ck("留下的是用户那张", imgstate.live_items()[0][1].get("src") == "user",
       str([x.get("src") for _, x in imgstate.live_items()]))
    ck("屏幕打了 ♻ 回收提示", "♻" in _out, _out.strip()[:80])
finally:
    restore(old_k)

print("=== L /l 跨进程加载历史:图不生效,但不许把 [[IMGREF:]] 字面量发给模型 ===")
old_l = setenv()
try:
    # 造一份"上一进程留下的历史":里有标记,但本进程账本里根本没有这些 ref
    imgstate.reset_image_refs()
    hist = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "帮我看这张图 [[IMGREF:r9000011]]"},
        {"role": "tool", "content": "已读取图片 #1: /tmp/x/panel.png(档位 900 px)\n[[IMGREF:r9000011]]"},
    ]
    ck("先确认这是脏标记(账本里没有)",
       "r9000011" not in imgstate._IMG_URLS and "r9000011" not in imgstate._IMG_GONE)

    # **只走真实建体入口**,不显式调用 adopt —— 否则下面就是自证
    req = {"messages": hist}
    rp = imgstate.attach_ref_map(req)
    ck("建体时把历史遗留标记认领为已回收(不是只在 /l 里做)",
       "r9000011" in imgstate._IMG_GONE)
    _msgs, _ = request.resolve_inputs(req)
    sent = json.dumps(_msgs, ensure_ascii=False)
    ck("请求里不再出现 [[IMGREF: 字面量", "[[IMGREF:" not in sent, sent[:160])
    ck("历史那条转成『已回收』文本", "图片已回收" in sent, sent[:160])
    ck("并带重看指引(模型能自愈)", "read_image" in sent)
    ck("图片部件数是 0(如实:图本体没随历史保存)", request.image_parts(_msgs) == 0,
       str(request.image_parts(_msgs)))
    if rp:
        os.unlink(rp)

    # 3) 负对照:同进程里**活着**的图绝不能被误判成已回收
    imgstate.reset_image_refs()
    live_req = {"messages": [{"role": "user", "content": "x"}]}
    imgstate.attach_ref_map(live_req)
    r1, _ = call(path="a.png")
    live_ref = json.loads(r1[len("IMGJSON:"):])["ref"]
    hist2 = [{"role": "user", "content": "看图 [[IMGREF:%s]]" % live_ref}]
    req2 = {"messages": hist2}
    rp2 = imgstate.attach_ref_map(req2)
    ck("负对照:活图的 ref 不被 adopt 误标",
       imgstate.ref_map().get(live_ref, {}).get("url", "") != "")
    _m2, _ = request.resolve_inputs(req2)
    ck("负对照:活图仍展开成 1 个部件", request.image_parts(_m2) == 1,
       str(request.image_parts(_m2)))
    if rp2:
        os.unlink(rp2)

    # 4) 加载时给出张数(用户端出声)
    ck("count_history_refs 数出去重后的张数",
       imgstate.count_history_refs(hist) == 1, str(imgstate.count_history_refs(hist)))
finally:
    restore(old_l)

print("\nRESULT total=%d pass=%d fail=%d" % (p + f, p, f))
sys.exit(0 if f == 0 else 1)