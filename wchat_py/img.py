"""img —— 图片/视觉的纯逻辑(迁移自 wchat.sh 的 img_* 族)。

只放**纯函数**:错误措辞判定、分档梯子等。碰文件系统/请求体/引用表的(`prepare_image`、
`img_build_map`、`describe_images`)按各自波次再迁。

退出码(见 `_contract`):
  0  成功(谓词结果 "0"/"1" 写 stdout)
  1  未知子命令

用法:
  python3 -m wchat_py.img reject_wording    # stdin=错误文本 -> stdout "0"(算不收图)/"1"
  python3 -m wchat_py.img inline_sides <max_side> <shrink> <ladder>
"""

from __future__ import annotations

import re
import sys

from . import _contract


def _magic_mime(data):
    """只靠文件头识别常见图片格式;识别不了返回空串。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 33 and data[12:16] == b"IHDR":
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 13:
        return "image/gif"
    if data.startswith(b"BM") and len(data) >= 14:
        return "image/bmp"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _encode_resized(im, side, fmt):
    """按格式编码缩放后的图片。JPEG 保持 JPEG(避免 PNG 体积暴涨);其余转 PNG。"""
    import io
    from PIL import Image as _I
    if fmt in ("JPEG", "JPG"):
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "image/jpeg"
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        if im.mode == "P":
            im = im.convert("RGBA")
    elif im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png"


def load_image(path, max_side=2048, max_bytes=None):
    """读取并验证一张本地图片,返回 dict:
      {url, mime, orig_side, actual_side, width, height, bytes, error}
    失败时 url=None,error 为面向用户的中文原因(绝不返回原路径冒充 URL)。

    与 `toolrun._encode_variant` 同口径的关键点:缩放不放大;不需要动就保留原字节/格式;
    JPEG 缩放后仍出 JPEG(原用户上传路径曾一律转 PNG,体积/画质双输)。
    """
    import base64
    import io
    import mimetypes
    import os
    import shutil
    import subprocess
    import tempfile
    out = {"url": None, "mime": "", "orig_side": 0, "actual_side": 0,
           "width": 0, "height": 0, "bytes": 0, "error": ""}
    try:
        p = os.path.expanduser(str(path or ""))
    except Exception:
        p = ""
    if not p or not os.path.isfile(p):
        out["error"] = "文件不存在或不是普通文件"
        return out
    try:
        with open(p, "rb") as f:
            head = f.read(64)
        fsize = os.path.getsize(p)
    except OSError as e:
        out["error"] = "无法读取文件: %s" % (e.strerror or e)
        return out
    if fsize <= 0:
        out["error"] = "文件为空"
        return out
    if fsize > int(os.environ.get("IMG_UPLOAD_MAX_FILE_BYTES") or 64 * 1024 * 1024):
        out["error"] = "原图文件过大(超过 IMG_UPLOAD_MAX_FILE_BYTES)"
        return out
    try:
        mb = int(max_bytes) if max_bytes is not None else int(
            os.environ.get("IMG_LIVE_MAX_BYTES") or 12 * 1024 * 1024)
    except (TypeError, ValueError):
        mb = 12 * 1024 * 1024
    try:
        max_side = int(max_side or 0)
    except (TypeError, ValueError):
        max_side = 2048

    try:
        import PIL  # noqa: F401
        _have_pil = True
    except Exception:
        _have_pil = False

    # 1) Pillow:能解码/验证 + 精确缩放 + 保格式
    if _have_pil:
        try:
            from PIL import Image, ImageOps
            with Image.open(p) as _raw:
                fmt = (_raw.format or "").upper()
                _raw.load()
                im = ImageOps.exif_transpose(_raw) if hasattr(ImageOps, "exif_transpose") else _raw.copy()
                if im is None:
                    im = _raw.copy()
                ow, oh = _raw.size
                w0, h0 = im.size
                need = bool(max_side and max(w0, h0) > max_side)
                if not need:
                    with open(p, "rb") as f:
                        data = f.read()
                    mime = Image.MIME.get(fmt) or mimetypes.guess_type(p)[0] or _magic_mime(data) or "image/png"
                    b64 = (len(data) + 2) // 3 * 4
                    if mb > 0 and b64 > mb:
                        out["error"] = "图片过大(base64 %d 字节超过 IMG_LIVE_MAX_BYTES=%d)" % (b64, mb)
                        return out
                    out.update({"url": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode()),
                                "mime": mime, "orig_side": max(ow, oh),
                                "actual_side": max(w0, h0), "width": w0, "height": h0,
                                "bytes": b64})
                    return out
                _ladder = inline_sides(str(max_side), os.environ.get("IMG_INLINE_SHRINK", "1"),
                                        os.environ.get("IMG_INLINE_SHRINK_LADDER", "1536 1024 768")).split()
                _sides = []
                for x in _ladder:
                    try:
                        xi = int(x)
                    except ValueError:
                        continue
                    if xi > 0 and xi not in _sides:
                        _sides.append(xi)
                if max_side > 0 and max_side not in _sides:
                    _sides.append(max_side)
                last_err = "缩图失败"
                for sside in _sides:
                    try:
                        work = im.copy()
                        work.thumbnail((sside, sside))
                        data, mime = _encode_resized(work, sside, fmt)
                    except Exception as e:
                        last_err = "编码失败: %s" % e
                        continue
                    b64 = (len(data) + 2) // 3 * 4
                    if mb > 0 and b64 > mb:
                        last_err = "压到最长边 %dpx 后仍超过 IMG_LIVE_MAX_BYTES(%d 字节)" % (sside, mb)
                        continue
                    out.update({"url": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode()),
                                "mime": mime, "orig_side": max(ow, oh),
                                "actual_side": int(max(work.size)), "width": work.size[0],
                                "height": work.size[1], "bytes": b64})
                    return out
                out["error"] = last_err
                return out
        except Exception as e:
            # Pillow 在场却打不开/解码失败 → 明确判损坏,不回退裸字节(否则坏图会进请求)
            out["error"] = "无法解码图片(文件损坏或格式不支持): %s" % (str(e).splitlines()[0] if str(e) else type(e).__name__)
            return out

    # 2) 无 Pillow:macOS sips 兜底(读尺寸/缩放)
    if shutil.which("sips"):
        try:
            g = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", p],
                               capture_output=True, text=True)
            nums = [int(x.split(":")[1]) for x in g.stdout.splitlines()
                    if "pixel" in x and ":" in x and x.split(":")[1].strip().isdigit()]
            if nums:
                ow, oh = nums[0], nums[1]
                if max_side and max(ow, oh) > max_side:
                    tmp = tempfile.mktemp(suffix=".png")
                    r = subprocess.run(["sips", "-Z", str(max_side), p, "--out", tmp],
                                       capture_output=True, text=True)
                    if r.returncode == 0 and os.path.isfile(tmp):
                        with open(tmp, "rb") as f:
                            data = f.read()
                        os.unlink(tmp)
                        ratio = float(max_side) / max(ow, oh)
                        w, h = max(1, round(ow * ratio)), max(1, round(oh * ratio))
                        b64 = (len(data) + 2) // 3 * 4
                        if mb > 0 and b64 > mb:
                            out["error"] = "压到最长边 %dpx 后仍超过 IMG_LIVE_MAX_BYTES(%d 字节)" % (max_side, mb)
                            return out
                        out.update({"url": "data:image/png;base64,%s" % base64.b64encode(data).decode(),
                                    "mime": "image/png", "orig_side": max(ow, oh),
                                    "actual_side": max(w, h), "width": w, "height": h, "bytes": b64})
                        return out
                with open(p, "rb") as f:
                    data = f.read()
                mime = _magic_mime(data) or mimetypes.guess_type(p)[0] or ""
                if not mime:
                    out["error"] = "无法识别图片格式(文件损坏或格式不支持)"
                    return out
                b64 = (len(data) + 2) // 3 * 4
                if mb > 0 and b64 > mb:
                    out["error"] = "图片过大(base64 %d 字节超过 IMG_LIVE_MAX_BYTES=%d)" % (b64, mb)
                    return out
                out.update({"url": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode()),
                            "mime": mime, "orig_side": max(ow, oh), "actual_side": max(ow, oh),
                            "width": ow, "height": oh, "bytes": b64})
                return out
        except Exception as e:
            out["error"] = "sips 处理失败: %s" % e
            return out

    # 3) 无 Pillow/sips:只接受文件头可识别的格式;超过 max_side 无法缩放时明确提示
    mime = _magic_mime(head + b"")
    if not mime:
        out["error"] = "无法识别图片格式(文件损坏或格式不支持)"
        return out
    try:
        with open(p, "rb") as f:
            data = f.read()
    except OSError as e:
        out["error"] = "无法读取文件: %s" % e
        return out
    b64 = (len(data) + 2) // 3 * 4
    if mb > 0 and b64 > mb:
        out["error"] = "图片过大(base64 %d 字节超过 IMG_LIVE_MAX_BYTES=%d)" % (b64, mb)
        return out
    out.update({"url": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode()),
                "mime": mime, "orig_side": 0, "actual_side": 0,
                "width": 0, "height": 0, "bytes": b64})
    return out


def load_data_url(path, max_side=2048):
    """兼容旧接口:返回 (url, mime, orig_side, actual_side);失败 url 为 None。

    调用方(用户上传)应优先用 `load_image()` 拿 error 原因,不要再把原路径当 url。
    """
    r = load_image(path, max_side=max_side)
    if not r.get("url"):
        return (None, "", 0, 0)
    return (r["url"], r.get("mime") or "", r.get("orig_side") or 0,
            r.get("actual_side") or 0)


def _not_then_support(lc: str) -> bool:
    """bash 的 `*"not"*"support"*`:存在 "not" 后面还有 "support"(顺序敏感)。"""
    return re.search(r"not.*support", lc, re.S) is not None


def reject_wording(t: str) -> bool:
    """这段报错算不算"模型不收图"?True=算。

    措辞来源是 2026-10-03 真实端点抓回的原文(见 bash 侧长注释与 .scratch/tokens.log):
      "Unexpected item type in content."(里面**没有** image/vision/not support 任何词)、
      "item must be dict and key[type]"。
    宽严取舍:**宁可漏判(继续试、多付一次失败)也不错判**(判错会把整个会话的内联能力
    永久关掉)。所以"格式/解码器/文件类型"这类排除先于命中。
    """
    if not t:
        return False
    lc = t.lower()
    group_img = ("image" in lc or "vision" in lc or "multimodal" in lc
                 or "图片" in t or "多模态" in t)
    group_no = ("not support" in lc or _not_then_support(lc) or "unsupport" in lc
                or "do not accept" in lc or "does not accept" in lc or "unsupported" in lc
                or "不支持" in t or "不接受" in t)
    group_excl = ("format" in lc or "decoder" in lc or "file type" in lc or "格式" in t)
    if group_img and group_no and not group_excl:
        return True
    # 二组:数组 content 被拒(纯文字档的典型回法),必须两个词同时在场
    if "unexpected item type" in lc and "content" in lc:
        return True
    if "item must be dict" in lc or "key[type]" in lc:
        return True
    # 三组:直接否认视觉能力的说法(不带 support/accept 字样)
    if ("not a vision model" in lc or "no vision capability" in lc or "no vision model" in lc
            or "lacks vision" in lc or "not support visual" in lc):
        return True
    return False


def cmd_reject_wording(argv) -> int:
    t = _contract.read_stdin_text()
    _contract.write_text("0" if reject_wording(t) else "1")
    return _contract.EXIT_OK


def _int_default(s, default=0) -> int:
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def inline_sides(max_side: str, shrink: str, ladder: str) -> str:
    """内联降档梯子:首档 IMG_INLINE_MAX_SIDE,随后把阶梯里**严格递减**的档并进来。

    与 bash 旧实现逐条对齐(tests/inline_image_test.sh 828-834 直接断言):
      · 首档永远在;`shrink != 1` 时只输出首档;
      · 阶梯逐个看:非纯数字跳过;必须 `0 < s < 上一档`(名单写乱也不会挂出更大的档);
      · 输出以空格连接。默认值由 bash 侧 `${VAR:-默认}` 解析后传入。
    """
    first = max_side if max_side != "" else "2048"
    out = [first]
    if _int_default(shrink if shrink != "" else "1", 1) != 1:
        return first
    first_num = _int_default(first, 0)
    for s in (ladder if ladder != "" else "1536 1024 768").split():
        if not re.match(r"^[0-9]+$", s):
            continue
        sn = int(s)
        if not (sn > 0 and sn < first_num):
            continue
        out.append(s)
        first_num = sn
    return " ".join(out)


def cmd_inline_sides(argv) -> int:
    a = list(argv) + ["", "", ""]
    _contract.write_text(inline_sides(a[0], a[1], a[2]))
    return _contract.EXIT_OK


_COMMANDS = {
    "reject_wording": cmd_reject_wording,
    "inline_sides": cmd_inline_sides,
}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write(
            "img: 未知子命令 %r(可用: %s)\n"
            % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS)))
        )
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))