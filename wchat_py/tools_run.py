#!/usr/bin/env python3
r"""B 阶段 1d：工具实现的 Python 版（**逐字复刻** bash 的输出，因为工具输出会进下一轮上下文）。

第一个工具：`list_dir`。bash 原文（`wchat.sh` 6031–6044）：
```bash
resolved=$(resolve_path "$path") || resolved=""
path_access "$path" r "列出目录" || return 0          # ← 授权, 留 bash
[[ -d "$resolved" ]] || { content="错误:目录不存在: $path"; return 0; }
files=$(find "$resolved" -maxdepth 1 -type f -exec basename {} \; | sort)
dirs=$(find "$resolved" -maxdepth 1 -mindepth 1 -type d -exec basename {} \; | sort)
content="目录 $path:\n[文件]\n${files:-"(空)"}\n\n[子目录]\n${dirs:-"(空)"}"
printf ' 已列出 %s\n' "$path"
```

**边界**：授权（`resolve_path`/`path_access`）留在 bash —— 它要弹确认；
本模块只负责"给定已解析的目录，产出 content 与状态行"。
"""
import os


def list_dir(resolved, display_path):
    """返回 (content, status_line)。`resolved` 必须是已通过授权的绝对路径。

    ⚠ 输出格式与 bash **逐字一致**（含 `\\n` 的位置、`(空)` 占位、状态行前导空格）。
    顺序：bash 是 `find … | sort`（字典序）；这里用 `sorted()`（码点序）。
    两者在纯 ASCII 下相同；中文名可能因 locale 差异而不同 —— 若 parity 红，先查这个。
    """
    if not os.path.isdir(resolved):
        return ("错误:目录不存在: %s" % display_path, None)
    try:
        names = os.listdir(resolved)
    except OSError as e:
        return ("错误:无法读取目录: %s(%s)" % (display_path, e.strerror or e),
                " ⛔ 无法读取目录:%s" % display_path)
    files = sorted(n for n in names if os.path.isfile(os.path.join(resolved, n)))
    dirs = sorted(n for n in names if os.path.isdir(os.path.join(resolved, n)))
    content = "目录 %s:\n[文件]\n%s\n\n[子目录]\n%s" % (
        display_path,
        "\n".join(files) if files else "(空)",
        "\n".join(dirs) if dirs else "(空)")
    return (content, " 已列出 %s" % display_path)



def read_file(resolved, display_path, offset, limit, read_max, work_root):
    """等价 bash `tool_read_file` 的格式化后半（授权 `path_access` 在 bash）。

    返回 (content, status_line)。status_line 是印到屏幕的进度行，**不进上下文**。
    · 非文件 → 错误 content（含解析结果与工作根）+ ` ⛔ 文件不存在:` 状态行
    · 是文件 → filefmt.read_fmt 出 content + ` 已读取 X(N 行)` 状态行

    状态行里的 N 是**文件总行数**(与 master 一致);本次实际返回更少时补一段
    "本次返回 M 行"。不补的话屏幕上写"已读取 cli.py(2078 行)"、上下文里只有 792 行,
    对不上账 —— 排查"上下文为什么这么大/这么小"时这条差别很关键。
    """
    if not os.path.isfile(resolved):
        return ("错误:文件不存在: %s(解析为 %s;工作根 %s)" % (display_path, resolved, work_root),
                " ⛔ 文件不存在:%s" % resolved)
    # 文档(.docx/.pdf):先转 Markdown 再复用下面同一套分页/行号。
    # 转不了(未装 markitdown / 老式 .doc / 扫描件无文字 / 损坏)→ 返回可行动说明,
    # **绝不把二进制当文本 decode** —— 否则模型读到一屏 \ufffd 乱码还以为读到了内容。
    from wchat_py import docread
    if docread.is_legacy_word(resolved):
        return (docread.legacy_hint(resolved), " 📄 文档未转换(老式 .doc 已忽略):%s" % display_path)
    if docread.is_doc(resolved):
        base = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
        st, text, md_file = docread.convert(resolved, os.path.join(base, "cache", "doc"))
        if st != "ok":
            return (text, " 📄 文档未转换:%s" % display_path)
        from wchat_py.filefmt import read_fmt
        src = md_file
        if not src:                       # 无缓存落盘时用临时文件承载,read_fmt 需一个路径
            import tempfile
            _fd, src = tempfile.mkstemp(prefix="wchat-doc-", suffix=".md")
            with os.fdopen(_fd, "w", encoding="utf-8") as _f:
                _f.write(text)
        j = read_fmt(src, display_path, offset, limit, read_max)
        _ret = j.get("returned")
        _total = j.get("shown") or max(j["lines"], _ret or 0)
        status = " 已读取 %s(%s 行·已转 Markdown)" % (display_path, _total)
        if _ret is not None and _ret != _total:
            status += "· 本次返回 %s 行" % _ret
        return (j["content"], status)
    from wchat_py.filefmt import read_fmt
    j = read_fmt(resolved, display_path, offset, limit, read_max)
    _ret = j.get("returned")
    # 总行数取 max(wc -l, 本次返回):末尾无换行的文件 wc -l 会少算一行,
    # 与 filefmt 里 shown_total 同一口径,免得屏上出现"2 行· 本次返回 3 行"。
    _total = j.get("shown") or max(j["lines"], _ret or 0)
    status = " 已读取 %s(%s 行)" % (display_path, _total)
    if _ret is not None and _ret != _total:
        status += "· 本次返回 %s 行" % _ret
    return (j["content"], status)


def grep(pattern, path, max_matches, max_col, work_root):
    """等价 bash `tool_grep`（授权 `path_access` 在 bash）。

    grep 本体走 subprocess（宪章 §2 豁免 1：外部二进制；不经 shell 解析）。
    返回 (content, status_line)。`path` 空 ⇒ 搜 work_root。
    """
    import subprocess
    from wchat_py.textutil import clip_bytes
    if not pattern:
        return ("错误:pattern 不能为空", None)
    if path:
        resolved = os.path.expanduser(path)
        if not os.path.isabs(resolved):
            resolved = os.path.join(work_root, resolved)
    else:
        resolved = work_root
    if not os.path.exists(resolved):
        return ("错误:路径不存在: %s" % path, None)
    cmd = ["grep", "-rnIE", "--exclude-dir=.git", "--exclude-dir=node_modules",
           "--exclude-dir=.venv", "-e", pattern, resolved]
    try:
        _to = float(os.environ.get("GREP_TIMEOUT") or 30)
    except (TypeError, ValueError):
        _to = 30.0
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=_to if _to > 0 else None)
    except subprocess.TimeoutExpired:
        return ("错误:grep 超时(>%ss),请缩小搜索路径或提高 GREP_TIMEOUT" % _to, None)
    except OSError as e:
        return ("错误:无法运行 grep: %s" % e, None)
    if p.returncode > 1:
        _err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return ("错误:grep 执行失败: %s" % (_err[0] if _err else "rc=%d" % p.returncode), None)
    lines = p.stdout.split(b"\n")
    if lines and lines[-1] == b"":
        lines = lines[:-1]
    sel = lines[:max_matches]
    joined = b"\n".join(sel) + (b"\n" if sel else b"")
    cl = clip_bytes(joined, max_col, "…(过长已截断)".encode())
    out = cl.decode("utf-8", "replace").rstrip("\n")
    if not out:
        return ('未找到匹配 "%s" 的内容。' % pattern, " 已搜索:%s" % pattern)
    return ('搜索 "%s" 的结果:\n%s' % (pattern, out), " 已搜索:%s" % pattern)


def write_file(resolved, display_path, text, work_root):
    """等价 bash `tool_write_file` 的核心（授权 / auto_backup / 熔断在别处）。

    非 auto 档 `auto_backup` / `auto_write_fuse_record` 是 no-op，故此处不调。
    返回 (content, status_line)。`text` 是模型给的 .content 原串。
    ⚠ 落盘 = text + '\\n'：bash 用 `jq -r` 输出原文会**追加一个换行**。
    """
    parent = os.path.dirname(resolved) or "."
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        return ("错误:无法创建目录: %s" % display_path, None)
    if text == "":
        data = b""
    elif text.endswith("\n"):
        data = text.encode("utf-8")
    else:
        data = (text + "\n").encode("utf-8")
    try:
        with open(resolved, "wb") as fh:
            fh.write(data)
    except OSError as e:
        return ("错误:写入文件失败: %s(%s)" % (display_path, e.strerror or e),
                " ⛔ 写入失败:%s" % resolved)
    try:
        with open(resolved, "rb") as fh:
            got = fh.read()
    except OSError as e:
        return ("错误:写入后无法校验: %s(%s)" % (display_path, e.strerror or e),
                " ⛔ 写入校验失败:%s" % resolved)
    if got != data:
        return ("错误:写入未落地或内容不一致: %s(期望 %d 字节,实际 %d 字节)"
                % (display_path, len(data), len(got)), " ⛔ 写入内容不一致:%s" % resolved)
    nlines = got.count(b"\n")
    msg = "✅ 已写入 %s(%d 行)· 实际落点 %s" % (display_path, nlines, resolved)
    if not os.path.isabs(display_path):
        msg += "\n" + "   (相对路径按工作根 %s 解析;若这不是你要的位置,改用绝对路径。工作根由进程启动时的目录决定,与后续 cd 无关)" % work_root
    return (msg, " 已写入 %s" % resolved)


def edit_file(resolved, display_path, old_string, new_string, work_root):
    """等价 bash `tool_edit_file`（授权 `path_access` 在 bash）。

    返回 (content, status_line)。
    ⚠ 复刻 bash 的两处"怪行为"：
      1. `data=$(<"$resolved")` 命令替换**剥掉文件末尾所有换行**，写回用 `printf '%s'`
         不补 ⇒ 成功编辑后文件末尾换行会**丢失**。这是原实现真实行为, 只做等价。
      2. count = 非重叠出现次数(与 bash `${data//old/}` 的口径一致)。
    """
    if not os.path.isfile(resolved):
        return ("错误:文件不存在: %s(解析为 %s;工作根 %s)" % (display_path, resolved, work_root),
                " ⛔ 文件不存在:%s" % resolved)
    if not old_string:
        return ("错误:old_string 不能为空", None)
    try:
        with open(resolved, "rb") as fh:
            raw = fh.read()
        data = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ("错误:%s 不是合法 UTF-8 文本,拒绝编辑(避免把二进制/其它编码文件改坏)" % display_path,
                " ⛔ 文件不是 UTF-8,未修改:%s" % resolved)
    except OSError as e:
        return ("错误:读取文件失败: %s(%s)" % (display_path, e.strerror or e), None)
    count = data.count(old_string)
    if count == 0:
        return ("错误:在 %s 中未找到指定内容,未做任何修改。请用 read_file 重新确认原文。" % display_path,
                " ⚠️  未找到待替换内容,文件未修改")
    if count > 1:
        return ("错误:指定内容在 %s 中出现 %d 次,不唯一,未做任何修改。请提供更长的上下文使其唯一。" % (display_path, count),
                " ⚠️  待替换内容出现 %d 次,不唯一,文件未修改" % count)
    new_data = data.replace(old_string, new_string, 1)
    try:
        with open(resolved, "wb") as fh:
            fh.write(new_data.encode("utf-8"))
    except OSError as e:
        return ("错误:写入文件失败: %s(%s)" % (display_path, e.strerror or e),
                " ⛔ 写入失败:%s" % resolved)
    return ("✅ 已修改 %s(替换 1 处)" % display_path, " 已修改 %s" % display_path)