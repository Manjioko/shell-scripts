"""webs —— 联网搜索工具的纯逻辑(迁移自 wchat.sh 的 web_search_build_body)。

按 provider 出原生搜索的**请求体**;新增一家接口 = 这里加一个分支。
不认识/未启用的 provider 返回 rc=1(业务性结果,调用方回退通用 web_fetch)。

退出码(见 `_contract`):
  0  成功,请求体 JSON 写 stdout
  1  该 provider 不支持(不回退 bash,调用方据此换路)

用法:
  python3 -m wchat_py.webs build_body <provider> <query> <model>
  python3 -m wchat_py.webs fetch_error <http_code> <url>   # -> 归因文案
"""

from __future__ import annotations

import json
import sys

from . import _contract


def build_body(provider: str, query: str, model: str):
    if provider == "mimo":
        # mimo 私有:tools 数组声明 web_search;force_search 强制必搜(否则模型可能凭记忆作答)
        return {
            "model": model,
            "messages": [{"role": "user", "content": query}],
            "tools": [{
                "type": "web_search",
                "search_result": True,
                "keyword": True,
                "max_keyword": 5,
                "force_search": True,
                "limit": 10,
            }],
            "thinking": {"type": "disabled"},
            "reasoning_effort": "high",
            "stream": False,
        }
    if provider == "qwen":
        # dashscope/qwen:顶层 enable_search 开联网,forced_search 强制必搜;
        # enable_thinking:false 关思考链(实测同查询开着要白烧 1429 reasoning token)。
        return {
            "model": model,
            "messages": [{"role": "user", "content": query}],
            "enable_search": True,
            "enable_thinking": False,
            "search_options": {"forced_search": True, "enable_source": False},
            "stream": False,
        }
    if provider == "deepseek":
        # DeepSeek 联网工具:在 chat/completions 上声明服务端工具 deepseek_web_search;
        # 搜索/抓取都在服务端完成,模型带引用作答,响应仍是 choices[0].message.content
        # (与 qwen/mimo 同构,故 toolrun 的 web_search 解析无需改)。默认关思考=普通联网搜索。
        # 注意:该服务端工具不能与其它 tools 同时声明 —— 我们是**单独发一个隔离请求**去搜,合规。
        return {
            "model": model or "deepseek-flash",
            "messages": [{"role": "user", "content": query}],
            "tools": [{"type": "deepseek_web_search"}],
            "thinking": {"type": "disabled"},
            "stream": False,
        }
    return None


def decode_html(data, content_type=""):
    """按 HTTP Content-Type / HTML meta 的 charset 解码;未知时 utf-8 → gb18030 → replace。"""
    import re as _re
    if isinstance(data, str):
        return data
    raw = data or b""
    ct = content_type or ""
    m = _re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", ct, _re.I)
    charset = m.group(1) if m else ""
    if not charset:
        m2 = _re.search(rb"<meta[^>]+charset\s*=\s*[\"']?([\w.:-]+)", raw[:4096], _re.I)
        if m2:
            charset = m2.group(1).decode("ascii", "ignore")
    for enc in [charset, "utf-8", "gb18030"]:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def html_to_text(html: str) -> str:
    """纯 Python HTML→可读文本(替代 w3m -dump 的默认路径)。

    去 script/style、块级标签转换行、解码实体、压缩普通文本空白；
    `<pre>` 内保留原有缩进与行结构(代码/日志块不被压成一行)。
    """
    from html.parser import HTMLParser

    class _P(HTMLParser):
        BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
                 "section", "article", "header", "footer", "pre", "blockquote", "table"}
        SKIP = {"script", "style", "noscript", "svg"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []          # [(text, is_pre)]
            self.skip = 0
            self.pre = 0

        def _emit(self, text):
            self.parts.append((text, self.pre > 0))

        def handle_starttag(self, tag, attrs):
            if tag in self.SKIP:
                self.skip += 1
            elif tag == "pre":
                self.pre += 1
                self._emit("\n")
            elif tag in self.BLOCK:
                self._emit("\n")

        def handle_endtag(self, tag):
            if tag in self.SKIP and self.skip:
                self.skip -= 1
            elif tag == "pre" and self.pre:
                self.pre -= 1
                self._emit("\n")
            elif tag in self.BLOCK:
                self._emit("\n")

        def handle_data(self, data):
            if self.skip:
                return
            self._emit(data)

    p = _P()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        return (html or "").strip()
    # 先把带 pre 标记的数据切成行,再只压缩普通文本行的空白
    lines, cur, cur_pre = [], [], False

    def _flush():
        nonlocal cur, cur_pre
        lines.append(("".join(cur), cur_pre))
        cur, cur_pre = [], False

    for data, is_pre in p.parts:
        chunks = data.split("\n")
        for i, ch in enumerate(chunks):
            if i > 0:
                _flush()
            if ch:
                cur.append(ch)
                cur_pre = cur_pre or is_pre
    _flush()
    out, blank = [], False
    for line, is_pre in lines:
        if is_pre:
            out.append(line.rstrip("\r"))
            blank = not line.strip()
            continue
        s = " ".join(line.split())
        if not s:
            if not blank:
                out.append("")
            blank = True
        else:
            out.append(s)
            blank = False
    return "\n".join(out).strip("\n")


def fetch_error(code: str, url: str) -> str:
    """抓取失败时按 HTTP 状态码细分原因,让模型正确归因(网络/站点问题,换 shell 命令不会改善)。"""
    if code == "000":
        return ("错误:无法连接 %s(HTTP 000:网络不可达或超时。换用 shell 命令不会改善,"
                "请更换站点或搜索引擎,或向用户说明网络限制)" % url)
    if code == "403" or code == "429":
        return ("错误:%s 返回 HTTP %s(被站点拒绝/限流,可能是反爬。"
                "换用 shell 命令不会改善,请更换站点)" % (url, code))
    if code[:1] in ("4", "5"):
        return "错误:%s 返回 HTTP %s(站点拒绝或服务器错误,请更换站点)" % (url, code)
    return "错误:无法获取 %s(HTTP %s,空响应)" % (url, code)


def cmd_build_body(argv) -> int:
    provider = argv[0] if len(argv) > 0 else ""
    query = argv[1] if len(argv) > 1 else ""
    model = argv[2] if len(argv) > 2 else ""
    body = build_body(provider, query, model)
    if body is None:
        return _contract.EXIT_FAIL
    _contract.write_text(json.dumps(body, ensure_ascii=False))
    return _contract.EXIT_OK


def cmd_fetch_error(argv) -> int:
    code = argv[0] if len(argv) > 0 else ""
    url = argv[1] if len(argv) > 1 else ""
    _contract.write_text(fetch_error(code, url))
    return _contract.EXIT_OK


_COMMANDS = {
    "build_body": cmd_build_body,
    "fetch_error": cmd_fetch_error,
}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write(
            "webs: 未知子命令 %r(可用: %s)\n"
            % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS)))
        )
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))