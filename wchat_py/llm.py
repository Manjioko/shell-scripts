"""llm —— W12-4:主/子请求的 HTTP/SSE 走**官方 OpenAI SDK**,不照搬 curl(见 docs §8.5)。

设计要点:
  · **依赖**:`openai` 是必需依赖(缺失 → 明确报错,不回退 curl);
  · **接口缝(seam)**:本模块把每个流事件编码成**一行 JSON** 写 stdout,由 bash 侧读去做
    终端渲染与累积。这样 HTTP/SSE 一次性收进 Python,终端层留在 bash(B 阶段)。
  · 事件形状:{"t":"text"|"reasoning"|"tool_calls"|"usage"|"done", "v":...}
  · 只做"发请求 + 解析流",不做任何终端绘制。

退出码(见 `_contract`):
  0  成功
  1  业务性失败(请求异常,stdout 里给 {"t":"error"} 一行)
  2  环境异常(缺 `openai` 依赖 / 入参非法)

用法:
  python3 -m wchat_py.llm check
  python3 -m wchat_py.llm stream        # stdin=请求 JSON -> stdout=事件 JSON-lines
"""

from __future__ import annotations

import json
import os
import sys

from . import _contract

DEP = "openai"
_IMAGE_TYPE = "image_url"


def _dep_error() -> str:
    return ("缺少 %s 依赖:brew 装的请 `brew reinstall wchat`(会重建 venv);"
            "从源码跑的用本解释器装 `pip3 install %s`"
            "(W12-4 的 HTTP/SSE 层已改用官方 SDK,不再回退 curl)。" % (DEP, DEP))


def _has_dep(name) -> bool:
    """模块真的可用吗(不 import,避免副作用)。"""
    try:
        import importlib.util as _ilu
        return _ilu.find_spec(name) is not None
    except Exception:
        return False


def _import_error_reason(e) -> str:
    """把 `_make_client` 阶段的 ImportError 分成人话。

    **不能一律当成"缺 openai"**——这是本项目一次真实误诊:socks5 代理下 httpx 需要
    `socksio`,没有就抛 `ImportError("Using SOCKS proxy, but the 'socksio' package
    is not installed")`。它在 `client = _make_client(...)` 里抛出,被笼统的
    `except ImportError` 抓成"缺少 openai 依赖",用户看到的是"我明明装了 openai",
    于是怎么重装都不好(报错位置离真因极远)。
    """
    s = str(e)
    if "socksio" in s.lower():
        return ("检测到 SOCKS 代理,但缺少 socksio 支持。修复:"
                "`brew reinstall wchat`(装 httpx[socks]);"
                "或临时取消代理(ALL_PROXY/HTTPS_PROXY/all_proxy)后重试")
    return "依赖不完整:%s" % s


# ------------------------------------------------------------------ 端点/接口风格
#
# wchat 历史上只接三家(qwen / deepseek / mimo),它们都吃私有字段 `thinking` 与
# `reasoning_effort`;而 OpenCode Console 这类通用 OpenAI 兼容网关只承诺标准 Chat
# Completions 字段。对后者继续无条件塞私有字段会 400(或把请求转译到不支持该字段的
# 上游时失败),所以请求体必须按端点区分"旧厂商扩展"与"标准 OpenAI"。

# 这些域名提供标准 OpenAI 兼容接口(哪怕模型名长得像 deepseek/qwen/mimo,也不能按
# 旧厂商判定——OpenCode Console 就同时托管 deepseek-v4.1-flash / qwen3.8-max /
# mimo-v2.6-flash 这些模型)。
_STANDARD_HOSTS = (
    "opencode.ai", "api.openai.com", "openrouter.ai",
    "api.groq.com", "api.together.xyz", "api.fireworks.ai",
    "api.siliconflow.cn", "api.deepinfra.com", "api.hyperbolic.xyz",
    "api.perplexity.ai", "api.venice.ai", "models.github.ai",
)


def _url_host_path(base_url: str):
    """拆出 (host, path),小写 host;解析失败时退回字符串粗切。"""
    u = (base_url or "").strip()
    try:
        from urllib.parse import urlsplit
        p = urlsplit(u)
        return (p.hostname or "").lower(), p.path or ""
    except Exception:
        s = u.lower()
        if "://" in s:
            s = s.split("://", 1)[1]
        host, _, path = s.partition("/")
        return host.split(":", 1)[0], "/" + path


def is_standard_host(base_url: str) -> bool:
    """按 BASE_URL 的 host 判断是不是已知的标准 OpenAI 兼容网关。"""
    host, _path = _url_host_path(base_url)
    return any(host == h or host.endswith("." + h) for h in _STANDARD_HOSTS)


def is_opencode_go(base_url: str) -> bool:
    """是不是 OpenCode Go 套餐端点(/inference/go/...)。"""
    host, path = _url_host_path(base_url)
    if host != "opencode.ai" and not host.endswith(".opencode.ai"):
        return False
    path = path.rstrip("/")
    return path == "/inference/go" or path.startswith("/inference/go/")


def _opencode_headers(base_url: str) -> dict:
    """OpenCode Console/Go 要求的客户端标识头。

    Go 端点硬性要求 `x-opencode-session`(缺了回 400 MissingSessionID),并要求客户端
    用自己的 User-Agent 而不是通用 SDK 名;会话 ID 取进程级 `WCHAT_SESSION_ID`
    (由 runtime 启动时生成一次并由子进程继承),未设时这里兜底生成。
    """
    host, _path = _url_host_path(base_url)
    if host != "opencode.ai" and not host.endswith(".opencode.ai"):
        return {}
    try:
        from wchat_py.version import __version__
        ua = "wchat/" + __version__
    except Exception:
        ua = "wchat"
    hdrs = {"User-Agent": ua}
    sid = (os.environ.get("WCHAT_SESSION_ID") or "").strip()
    if not sid:
        import uuid
        sid = "ses_" + uuid.uuid4().hex
        os.environ["WCHAT_SESSION_ID"] = sid
    hdrs["x-opencode-session"] = sid
    return hdrs


def expand_opencode_base(u: str) -> str:
    """OpenCode 文档给的是「Base URL + 路径」两段式;把只写到前缀的地址补成 SDK 根。

    例如 `https://opencode.ai/inference` / `.../inference/go` 分别对应
    `/inference/openai/v1`、`/inference/go/openai/v1`。已经是完整前缀的(以及其它
    域名)原样返回,不做任何猜测。
    """
    s = (u or "").strip().rstrip("/")
    if not s:
        return s
    try:
        from urllib.parse import urlsplit, urlunsplit
        p = urlsplit(s)
    except Exception:
        return s
    host = (p.hostname or "").lower()
    if host != "opencode.ai" and not host.endswith(".opencode.ai"):
        return s
    path = p.path.rstrip("/")
    mapping = {
        "/inference": "/inference/openai/v1",
        "/inference/openai": "/inference/openai/v1",
        "/inference/go": "/inference/go/openai/v1",
        "/inference/go/openai": "/inference/go/openai/v1",
    }
    new_path = mapping.get(path)
    if not new_path:
        return s
    return urlunsplit((p.scheme, p.netloc, new_path, p.query, p.fragment))


def api_style(base_url="", model="") -> str:
    """返回 "legacy"(带 thinking/reasoning_effort 扩展)或 "openai"(标准字段)。

    判定顺序:
      1. 显式环境变量 `WCHAT_API_STYLE=openai|standard|generic` / `legacy|vendor`
         优先(配置文件里写一行即可对所有未知兼容端强制指定);
      2. 已知标准网关(OpenCode / OpenAI / OpenRouter 等)恒为标准 —— 必须在按模型名
         判定之前,否则 `opencode.ai + deepseek-v4.1-flash` 会被误判成 DeepSeek 直连;
      3. 旧厂商(qwen/deepseek/mimo)按域名或模型名前缀识别为 legacy;
      4. 其余未知 OpenAI 兼容端点默认标准(通用模式),不再夹带厂商私有字段。
    """
    explicit = (os.environ.get("WCHAT_API_STYLE") or "").strip().lower()
    if explicit in ("openai", "standard", "generic"):
        return "openai"
    if explicit in ("legacy", "vendor", "native"):
        return "legacy"
    if is_standard_host(base_url):
        return "openai"
    u = (base_url or "").lower()
    m = (model or "").lower()
    if "xiaomimimo" in u or "mimo" in u or m.startswith("mimo"):
        return "legacy"
    if any(k in u for k in ("maas.aliyuncs.com", "dashscope", "aliyuncs.com")) \
            or m.startswith(("qwen", "qwq")):
        return "legacy"
    if "deepseek" in u or m.startswith("deepseek"):
        return "legacy"
    return "openai"


def default_api_key_header(base_url="", model="") -> str:
    """旧厂商默认补 `api-key` 兼容头;标准网关只走 SDK 的 Authorization: Bearer。

    用户显式设了 `API_KEY_HEADER`(环境或 ~/.ct/config)则原样尊重(空串=不发)。
    """
    if "API_KEY_HEADER" in os.environ:
        return os.environ.get("API_KEY_HEADER") or ""
    return "api-key" if api_style(base_url, model) == "legacy" else ""


def _normalize_base_url(base_url: str) -> str:
    """把**完整端点**折成 SDK 要的"根"。

    本项目的历史约定是 `BASE_URL` = 完整端点(如 `https://api.deepseek.com/chat/completions`,
    见脚本「切换模型需要改这里」注释里列的三家地址),curl 就是 POST 这个整 URL。而
    SDK 的 `base_url` 语义是**根**,它会再拼 `/chat/completions` —— 直接透传会得到
    `.../chat/completions/chat/completions`,服务端回 **404**(2026-xx 用户实跑 `wchat -dp`
    复现)。所以这里剥掉已知的端点后缀;传进来的若是根(`.../v1`)则原样保留。
    OpenCode 只写到 `/inference` 或 `/inference/go` 的地址先补成 `/openai/v1` 根。
    """
    u = expand_opencode_base((base_url or "").rstrip("/"))
    for suf in ("/chat/completions", "/completions"):
        if u.endswith(suf):
            return u[: -len(suf)]
    return u


def _make_client(base_url, api_key, api_key_header=""):
    """构造 SDK 客户端。缺依赖 → ImportError 由调用方转成 rc=2。"""
    from openai import OpenAI          # noqa: 延迟导入,便于"缺失时报清楚"
    headers = _opencode_headers(base_url)
    if api_key_header:                 # 如 MiMo 需要的兼容头 api-key
        headers[api_key_header] = api_key
    return OpenAI(base_url=_normalize_base_url(base_url), api_key=(api_key or "sk-no-key"),
                  default_headers=headers or None)


def _has_image(messages) -> bool:
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, list):
            for it in c:
                if isinstance(it, dict) and it.get("type") == _IMAGE_TYPE:
                    return True
    return False


def _thinking_type(v):
    """把 `thinking` 归一成**字符串**。

    它到 build_kwargs 时有两种形状:bash 建的请求体里已是 `{"type": "disabled"}`(curl 时代的
    形状,见 wchat.sh 请求体 jq 的 `thinking: {type: $thinking}`),也可能直接是字符串。
    **SDK 侧要字符串**(包成 extra_body 的那一层由这里负责)——漏了归一化就会双包成
    `{"type": {"type": "disabled"}}`,服务端 serde 把内层 map 的键名当枚举变体名去找,
    于是报 `thinking.type: unknown variant 'type', expected one of adaptive, enabled, disabled`
    (2026-xx 用户实跑 422 复现)。同一个漏归一化还会让下面 `thinking == "disabled"` 恒为假
    (对象 != 字符串),于是"带图 + 关思考"那条 reasoning_effort 规则**从未生效**。
    """
    if isinstance(v, dict):
        return v.get("type") or "disabled"
    return v or "disabled"


def _standard_reasoning_effort():
    """标准模式默认不发 reasoning_effort(default 等同不发送,由厂商决定)。"""
    return (os.environ.get("WCHAT_REASONING_EFFORT") or "").strip()


def _effort_value(v):
    """request/env 的强度归一:default/空 → ""(不发送);其余原样小写。"""
    s = str(v if v is not None else "").strip().lower()
    return "" if s in ("", "default") else s


def build_kwargs(model, messages, tools, thinking, base_url="", style=None,
                 reasoning_effort=None):
    """把请求体各字段整理成 `client.chat.completions.create(**kwargs)`。

    `reasoning_effort`:
      · None(旧直接调用方)保持历史契约:标准端读 env,legacy 走 带图+关思考→none/否则 high;
      · 传入 request 值(运行时 `_call_llm` 总是传):default/空 ⇒ **不发送**该字段,
        其余(low/medium/high/max)原样发送,是否被模型支持由厂商决定(不支持会报错)。
    辅助请求走 `build_nonstream_kwargs`,**不**受思考强度影响。
    """
    if style is None:
        style = api_style(base_url, model) if base_url else "legacy"
    kw = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if style == "openai":
        eff = _effort_value(_standard_reasoning_effort() if reasoning_effort is None
                            else reasoning_effort)
        if eff:
            kw["reasoning_effort"] = eff
    else:
        thinking = _thinking_type(thinking)
        if reasoning_effort is None:
            # 旧直接调用/历史自测兼容路径
            effort = "none" if (thinking == "disabled" and _has_image(messages)) else "high"
            kw["reasoning_effort"] = effort
        else:
            eff = _effort_value(reasoning_effort)
            if eff:
                kw["reasoning_effort"] = eff
        kw["extra_body"] = {"thinking": {"type": thinking}}
    if tools:
        kw["tools"] = tools
    return kw


def build_nonstream_kwargs(model, messages, tools=None, base_url="", style=None):
    """非流式辅助调用(审批器/标题/压缩/技能)的 kwargs;不发送 reasoning_effort。

    主对话的思考强度是会话级选项,但产物不传给辅助请求(它们要快/省,且部分上游
    不支持该字段)。legacy 仍发 thinking disabled;标准端只发基础字段。
    """
    if style is None:
        style = api_style(base_url, model) if base_url else "legacy"
    kw = {
        "model": model or "default",
        "messages": messages,
        "stream": False,
    }
    if style != "openai":
        kw["extra_body"] = {"thinking": {"type": "disabled"}}
    if tools:
        kw["tools"] = tools
    return kw


def _delta_reasoning(delta):
    """`reasoning_content` 是厂商额外字段:SDK 可能放在属性上,也可能在 model_extra。"""
    rc = getattr(delta, "reasoning_content", None)
    if rc is None:
        extra = getattr(delta, "model_extra", None) or {}
        rc = extra.get("reasoning_content")
    return rc


def _tool_delta(t):
    fn = getattr(t, "function", None)
    return {
        "index": getattr(t, "index", None),
        "id": getattr(t, "id", None),
        "name": getattr(fn, "name", None),
        "arguments": getattr(fn, "arguments", None),
    }


def encode_chunk(chunk) -> "list":
    """把 SDK 的一个流 chunk 编码成事件列表(纯函数,便于无依赖测试)。"""
    evs = []
    u = getattr(chunk, "usage", None)
    if u is not None:
        d = getattr(u, "prompt_tokens_details", None)
        evs.append({"t": "usage", "v": {
            "prompt": getattr(u, "prompt_tokens", None),
            "completion": getattr(u, "completion_tokens", None),
            "total": getattr(u, "total_tokens", None),
            # 刀1:缓存命中与图片计费(某些端点缺字段 → 0,不沿用上一轮)
            "cached": getattr(d, "cached_tokens", 0) if d is not None else 0,
            "image": getattr(d, "image_tokens", 0) if d is not None else 0}})
    for ch in (getattr(chunk, "choices", None) or []):
        d = getattr(ch, "delta", None)
        if d is not None:
            c = getattr(d, "content", None)
            if c:
                evs.append({"t": "text", "v": c})
            rc = _delta_reasoning(d)
            if rc:
                evs.append({"t": "reasoning", "v": rc})
            tc = getattr(d, "tool_calls", None)
            if tc:
                evs.append({"t": "tool_calls", "v": [_tool_delta(t) for t in tc]})
        fr = getattr(ch, "finish_reason", None)
        if fr:
            evs.append({"t": "done", "v": fr})
    return evs


def _emit(ev) -> None:
    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def cmd_check(argv) -> int:
    try:
        import openai  # noqa: F401
    except ImportError:
        sys.stderr.write(_dep_error() + "\n")
        return _contract.EXIT_ENV
    sys.stderr.write("openai 可用\n")
    return _contract.EXIT_OK


def _build_timeout(req):
    """给 SDK 的 timeout:停滞兜底走 **httpx 的 read timeout**。

    等价于 curl 时代的 `--speed-time "$SSE_STALL_TIMEOUT" --speed-limit 1`(连接建立后
    平均速率 <1B/s 持续该秒数即断开并报错),把"服务端静默挂死、读循环无限 pending"
    降级成可恢复的报错。**不能用总超时顶替**:总超时会把健康的长流一起砍掉。
    bash 侧由 `SSE_STALL_TIMEOUT` 派生 `export WCHAT_LLM_STALL`(单一出处仍在 bash)。

    httpx 缺失时**不崩**:退化为 SDK 默认 timeout(只是失去停滞兜底语义)。
    这条不是理论防御——openai 3.x 就不再传递依赖 httpx,而 requirements 里
    只写了 openai 时,brew 装出来的 venv 会缺它,表现为一启动就 ModuleNotFoundError。
    """
    try:
        import httpx
    except ImportError:
        httpx = None
    stall = req.get("stall") or os.environ.get("WCHAT_LLM_STALL", "")
    if stall and httpx is not None:
        try:
            return httpx.Timeout(connect=15.0, read=float(stall),
                                 write=15.0, pool=15.0)
        except ValueError:
            pass
    total = req.get("timeout") or os.environ.get("WCHAT_LLM_TIMEOUT", "")
    if total:
        try:
            return float(total)
        except ValueError:
            pass
    return None


def cmd_stream(argv) -> int:
    try:
        req = json.loads(_contract.read_stdin_text())
    except Exception as e:
        sys.stderr.write("llm: 请求 JSON 解析失败: %s\n" % e)
        return _contract.EXIT_ENV
    # base_url / api_key / 兼容头:JSON 未给则取环境(bash 侧已 export BASE_URL/API_KEY)
    base_url = req.get("base_url") or os.environ.get("BASE_URL", "")
    api_key = (req.get("api_key") or os.environ.get("WCHAT_API_KEY")
               or os.environ.get("API_KEY", ""))
    hdr = req.get("api_key_header")
    if hdr is None:
        hdr = default_api_key_header(base_url, req.get("model", ""))
    try:
        client = _make_client(base_url, api_key, hdr)
    except ImportError as e:
        # openai 确实不在 → 缺依赖;openai 在却抛 ImportError → 是它的某个传递依赖
        # (典型:socks 代理缺 socksio),必须把真实原因说出来,别误报"缺 openai"。
        if not _has_dep(DEP):
            sys.stderr.write(_dep_error() + "\n")
            return _contract.EXIT_ENV
        _emit({"t": "error", "v": _import_error_reason(e)})
        return _contract.EXIT_FAIL
    except Exception as e:
        # 凭据缺失/URL 非法等在**构造客户端**阶段就抛(SDK 不联网先校验 key)。
        # 必须在这里转成 error 事件:否则异常冒到 stderr,读循环把它当 api_error 拼进
        # "⚠️ API 请求失败: ..." 里,用户看到的是**一整段 Python Traceback**(用户实跑见过),
        # 既看不懂也暴露内部路径。
        _emit({"t": "error", "v": "客户端初始化失败(检查 API_KEY/BASE_URL): %s" % e})
        return _contract.EXIT_FAIL
    try:
        from wchat_py.request import resolve_inputs, image_parts
        msgs, tools = resolve_inputs(req)      # 文件输入/展开的唯一出处(见 request.resolve_inputs)
    except Exception as e:
        _emit({"t": "error", "v": "读取输入失败: %s" % e})
        return _contract.EXIT_FAIL
    # `start` 事件:告诉 bash 侧"这次请求里有多少个图片部件"。img_token_sample 靠它标定单价,
    # 不能再靠解析请求体文本(切换后请求体里只剩 [[IMGREF:id]] 标记,数出来是 0)。
    _emit({"t": "start", "v": {"image_parts": image_parts(msgs)}})
    kwargs = build_kwargs(req.get("model", ""), msgs, tools,
                          req.get("thinking", "disabled"), base_url=base_url,
                          reasoning_effort=req.get("reasoning_effort"))
    to = _build_timeout(req)
    if to is not None:
        kwargs["timeout"] = to
    try:
        stream = client.chat.completions.create(**kwargs)
        for chunk in stream:
            for ev in encode_chunk(chunk):
                _emit(ev)
    except KeyboardInterrupt:
        # 终端 Ctrl+C 会同时打到本进程(与父进程同进程组)。**静默退 130**:
        # 父进程那边已按"本轮输出丢弃"处理,这里再打一段 traceback 只会刷屏
        # (用户实测的日志里就是双份栈:父一份、子一份)。
        return 130
    except Exception as e:
        _emit({"t": "error", "v": str(e)})
        return _contract.EXIT_FAIL
    return _contract.EXIT_OK


_COMMANDS = {"check": cmd_check, "stream": cmd_stream}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write("llm: 未知子命令 %r\n" % (argv[0] if argv else ""))
        return _contract.EXIT_ENV
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))