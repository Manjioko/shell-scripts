#!/usr/bin/env python3
"""运行期装配:配置读取、环境默认值、解释器兜底、轮次记账。

它回答的问题是"这次进程该按什么参数跑",不碰会话内容、不碰终端、不碰工具。
`cli.main` 在启动时调一次;`repl`/`session` 在需要时会读 `_auto_summary` 之类的展示串。

`_runtime_fallback()` 是这里的重点:brew 升级会删掉旧 Cellar,而正在跑的进程
`sys.executable` 仍指向旧目录 —— 所有 spawn 子进程的地方都必须经它取解释器。
"""
import os
import subprocess
import sys


def _brew_prefix():
    """问 brew 自己的 prefix —— Linux/WSL 上是 `/home/linuxbrew/.linuxbrew`。

    硬编码 `/opt/homebrew`、`/usr/local` 只覆盖 macOS;Linux 上这两条一条都不存在,
    兜底于是落到**没有 openai 的系统 python3**,用户看到的是"缺少 openai 依赖"。
    """
    try:
        r = subprocess.run(["brew", "--prefix"], capture_output=True,
                           text=True, timeout=10)
        if r.returncode == 0 and (r.stdout or "").strip():
            return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _can_import_openai(exe):
    """该解释器**真能 import openai** 吗。

    `_suitable` 只验"存在 + 可执行 + 版本达标"。Linux 的系统 python3 版本够新却
    没有 openai,挑中它等于让子进程报"缺少 openai 依赖"——报错位置离真因很远。
    """
    if not exe:
        return False
    try:
        if sys.executable and os.path.abspath(exe) == os.path.abspath(sys.executable):
            import importlib.util as _ilu
            return _ilu.find_spec("openai") is not None
    except Exception:
        pass
    try:
        r = subprocess.run([exe, "-c", "import openai"],
                           capture_output=True, timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _seam():
    """“留在 cli 的会话入口”(标题生成)——调用时取,理由见 toolrun._seam()。"""
    from wchat_py import cli
    return cli


def _skills_dir_default():
    return os.environ.get("SKILLS_DIR_DEFAULT") or os.path.join(
        os.environ.get("HOME", ""), "." + "c" + "t", "skills")


def _load_ct_config():
    """源化 ~/.ct/config 到环境。

    与 master 的三条语义对齐(每一条都曾经不同步,踩过):
      1. **已经拿到 key 就不读文件**(master:`[[ -z "${API_KEY:-}" ]]` 才 source)——
         否则配置文件会盖掉命令行/环境里显式给的凭据,表现为"改了 env 没用";
      2. **权限不是 600/400 就拒绝加载并提示**——文件里有明文 key,同机他人可读
         等于把 key 交出去(master 的 stat 校验);
      3. 文件里的键**不覆盖**已存在的环境变量(环境变量优先级更高,便于临时试值)。
    只认 KEY=value 行,跳过注释/空行;行尾 ` # ...` 注释剥掉;值去引号。
    """
    # 只跳过把配置文件里的凭据覆盖到已显式提供的环境变量上;其它配置
    # (BASE_URL/FLASH_MODEL/CTX_WINDOW/TTS_*/SUBTITLE_* 等)仍必须加载,
    # 否则用户 export 了 API_KEY 就会静默丢掉整份 ~/.ct/config。
    _has_env_key = bool(os.environ.get("API_KEY") or os.environ.get("WCHAT_API_KEY"))
    _ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
    p = os.path.join(_ct, "config")
    try:
        mode = os.stat(p).st_mode & 0o777
    except OSError:
        return
    if mode not in (0o600, 0o400):
        sys.stderr.write("✗ %s 权限为 %o(应为 600),已拒绝加载: chmod 600 \"%s\"\n"
                         % (p, mode, p))
        return
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                if not k or not (k[0].isalpha() or k[0] == "_"):
                    continue
                if " #" in v:
                    v = v.split(" #", 1)[0]
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                if _has_env_key and k in ("API_KEY", "WCHAT_API_KEY"):
                    continue
                if k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


def reload_ct_config():
    """**强制**重读 ~/.ct/config 的主对话四项并覆盖环境(会话内切换厂商用)。

    与 `_load_ct_config` 的区别是刻意的,不能合并:
      · `_load_ct_config` 是**启动期**一次性源化,有三条"不覆盖"语义(已拿到 key 就不读、
        键已存在就不覆盖),那是为了防止配置文件盖掉命令行/环境里的显式凭据;
      · 本函数是**用户点了"换厂商"之后的显式动作**,必须覆盖 —— 否则切完仍发往旧地址,
        表现是"选了 qwen 却还是 deepseek 的回复",而这**不会报任何错**。

    只覆盖主对话的四个键(GROUP_KEYS),不碰 CTX_WINDOW/TTS_* 等与厂商无关的项。
    返回实际写入的 {KEY: value}(空 dict = 没读到/权限不对)。

    权限校验保留:文件里有明文 key,不是 600/400 就拒绝加载(与 `_load_ct_config` 同一条铁律)。
    失败抛 RuntimeError,由调用方转成一句人话(不静默切成半套配置)。
    """
    from wchat_py import setup as _setup
    p = _setup.config_path()
    try:
        mode = os.stat(p).st_mode & 0o777
    except OSError as e:
        raise RuntimeError("读不到配置 %s: %s" % (p, e))
    if mode not in (0o600, 0o400):
        raise RuntimeError("配置 %s 权限为 %o(应为 600),拒绝加载: chmod 600 \"%s\"" % (p, mode, p))
    try:
        cfg = _setup.read_config()
    except OSError as e:
        raise RuntimeError("读不到配置 %s: %s" % (p, e))
    missing = [k for k in ("BASE_URL", "WCHAT_API_KEY", "FLASH_MODEL")
               if not (cfg.get(k) or "").strip()]
    if missing:
        raise RuntimeError("模型组缺少必要配置: %s(请在 wchat -config edit 里补齐)"
                           % ", ".join(missing))
    applied = {}
    for k in ("BASE_URL", "WCHAT_API_KEY", "FLASH_MODEL", "PRO_MODEL"):
        v = (cfg.get(k) or "").strip()
        if k == "PRO_MODEL" and not v:
            v = (cfg.get("FLASH_MODEL") or "").strip()
        if v:
            os.environ[k] = v
            applied[k] = v
    # 旧别名 API_KEY 必须清掉:llm 侧取值顺序是 WCHAT_API_KEY → API_KEY,
    # 但别处(如 setup._effective / 工具)也会读 API_KEY;留着旧厂商的 key 会在某条路径上串号。
    if "WCHAT_API_KEY" in applied:
        os.environ.pop("API_KEY", None)
    # 联网方式按新家重算(原值是 setdefault,不删就不会变 —— 切到 qwen 仍用 deepseek 的搜索体)。
    os.environ.pop("WEB_SEARCH_PROVIDER", None)
    os.environ["WEB_SEARCH_PROVIDER"] = _detect_web_provider()
    # 模型归位到新组的 flash(与 set_flash 语义一致:切厂商=回到该家的默认档)。
    if applied.get("FLASH_MODEL"):
        os.environ["WCHAT_MODEL"] = applied["FLASH_MODEL"]
        os.environ["WCHAT_THINKING"] = "enabled"
    return applied


def _detect_web_provider():
    """复刻 bash detect_web_search_provider:按 BASE_URL 与 flash 模型判断家在谁家。"""
    base = os.environ.get("BASE_URL", "")
    fm = os.environ.get("FLASH_MODEL", "") or os.environ.get("WCHAT_MODEL", "")
    # 标准 OpenAI 兼容网关(OpenCode/OpenRouter/OpenAI 等)没有这三家的服务端联网
    # 工具;必须在按模型名前缀判定前拦住 —— OpenCode 也托管 deepseek/qwen/mimo 模型,
    # 误判成 deepseek 会把私有工具 `deepseek_web_search` 发过去导致请求 400。
    try:
        from wchat_py.llm import api_style
        if api_style(base, fm) == "openai":
            return "none"
    except Exception:
        pass
    if "xiaomimimo" in base or "mimo" in base or fm.startswith("mimo"):
        return "mimo"
    if any(k in base for k in ("maas.aliyuncs.com", "dashscope", "aliyuncs.com")) \
            or fm.startswith("qwen") or fm.startswith("qwq"):
        return "qwen"
    if "deepseek" in base or fm.startswith("deepseek"):
        # DeepSeek 也提供对话内联网工具(deepseek_web_search),走 chat/completions,见 webs.build_body。
        return "deepseek"
    return "none"


def apply_think_flag(value):
    """把 `-tf=0|1|2`(或别名 on/off)落到环境变量(展示档位)。

    属于"用户以为切了档却还是原样"那类**不报错**的故障,所以非法值必须说出来;
    但它也不该拦住启动 —— 告警后按默认(极简 0)继续。
    """
    v = str(value or "").strip()
    if not v:
        return
    from wchat_py.render import set_tf_mode
    if set_tf_mode(v) is None:
        sys.stderr.write("⚠ -tf 只接受 0/1/2(或 on/off)(收到 %r),本次按默认:极简\n" % v)


def _apply_runtime_defaults():
    """补齐 bash 的派生默认值:窗口/压缩阈值/联网方式/超时。缺这些 -md/-u 显示全 0/空。"""
    # 进程级会话 ID:OpenCode Go 要求每次请求带稳定的 x-opencode-session,子进程
    # (llm stream)继承同一值;apilog 也用它归并同一次会话。用户可显式设环境变量覆盖。
    if not os.environ.get("WCHAT_SESSION_ID"):
        import uuid as _uuid
        os.environ["WCHAT_SESSION_ID"] = "ses_" + _uuid.uuid4().hex
    os.environ.setdefault("CTX_WINDOW", "1000000")
    try:
        _ctx = int(os.environ.get("CTX_WINDOW") or 1000000)
    except ValueError:
        _ctx = 1000000
    os.environ.setdefault("TOKEN_THRESHOLD", str(_ctx * 3 // 4))
    # 越界判据与压缩点**必须是两个数**(master 亦然):压缩点抬到窗口 75% 时,
    # 若判据跟着抬,真越界就会被误判成"网络抖动"而反复重试。这里取 5/8。
    os.environ.setdefault("CTX_OVERFLOW_GATE", str(_ctx * 5 // 8))
    os.environ.setdefault("WEB_SEARCH_TIMEOUT", "90")
    _wp = os.environ.get("WEB_SEARCH_PROVIDER", "")
    if _wp in ("", "auto"):
        os.environ["WEB_SEARCH_PROVIDER"] = _detect_web_provider()
    # ── TTS(文本转语音)默认值(见 docs/tts-tool.md)──────────────────────────
    # 供应商可替换:BASE/KEY 独立于主对话,默认打头阵 mimo;用户可在 ~/.ct/config 里覆盖
    # TTS_VOICE / TTS_MODEL / TTS_API_KEY 等(任意 KEY=value 行会被 _load_ct_config 读入)。
    # **TTS_MODEL 必填、无默认**:没配就不提供 TTS 服务(模型名是行为真源,且不能替用户瞎猜模型)。
    # **key 不在这里写死**(项目铁律:明文 key 不进仓库),解析见 tts.resolve_key。
    os.environ.setdefault("TTS_VOICE", "mimo_default")
    os.environ.setdefault("TTS_FORMAT", "wav")
    os.environ.setdefault("TTS_BASE_URL", "https://api.xiaomimimo.com/v1/chat/completions")
    os.environ.setdefault("TTS_TIMEOUT", "120")
    # ── 字幕(音频转字幕)默认值(见 docs/subtitle-tool.md)──────────────────────
    # 字幕依赖是**可选**的:不进 requirements.txt、首启**不装**(用户明确要求,避免
    # 几 MB~几百 MB 的重依赖拖慢首次安装)。缺依赖/模型时工具返回安装/下载指引。
    # 模型档位默认 small(用户定调);模型缓存放 ~/.ct/asr/models(不污染工作目录)。
    _ct_home = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct")
    os.environ.setdefault("SUBTITLE_ASR_MODEL", "small")
    os.environ.setdefault("SUBTITLE_MODEL_DIR", os.path.join(_ct_home, "asr", "models"))
    os.environ.setdefault("SUBTITLE_LANG", "zh")
    os.environ.setdefault("SUBTITLE_TIMEOUT", "600")
    os.environ.setdefault("SUBTITLE_MAX_SECONDS", "3600")
    os.environ.setdefault("SUBTITLE_ENABLE", "on")


def _runtime_fallback():
    """`sys.executable` 若已消失(Homebrew 升级删掉旧 Cellar),换一个能用的解释器。

    真实故障:升级到新版时旧版本目录被清掉,而**正在运行**的进程 `sys.executable`
    还指着 `<旧 Cellar>/libexec/venv/bin/python`;调用方用它 spawn 子进程
    (`_run.py llm stream`、`wchat_py/mdrender.py`、repl 的 history helper)就会
    FileNotFoundError 直接崩栈,而不是给出一句能看懂的话。
    兜底顺序:环境里显式给的 → 当前 Cellar 里的 venv(按路径推断) → 系统 python3。

    ⚠ **每个候选都要过 `bootstrap._suitable()`**(存在 + 可执行 + 版本达标),不是
    "路径存在就用"。原因:这里的解释器是拿去 spawn 子进程(`_run.py llm stream`)的,
    子进程必须能 import openai/httpx —— 那几个包装在 venv 里,不在 `/usr/bin/python3`。
    旧实现只看 `os.path.exists`,于是在"brew 升级删了旧 Cellar、opt 链接也还没重建"
    的窗口里会退到系统 3.9:子进程 `ImportError: No module named openai`,
    而主进程一切正常 —— 报错位置离真因很远。
    """
    exe = sys.executable or ""
    if exe and os.path.exists(exe):
        return exe
    _cand = []
    _fixed = os.environ.get("WCHAT_PYTHON", "")
    if _fixed:
        _cand.append(_fixed)
    # <Cellar>/wchat/<ver>/libexec/wchat_py/runtime.py → 同级 venv/bin/python
    _here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _cand.append(os.path.join(_here, "venv", "bin", "python"))
    # brew prefix 先动态问(Linux 是 /home/linuxbrew/.linuxbrew),再硬编码兜底
    _pfxs = []
    _bp = _brew_prefix()
    if _bp:
        _pfxs.append(_bp)
    for _p in ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew"):
        if _p not in _pfxs:
            _pfxs.append(_p)
    # brewed opt 链接(版本无关;`brew reinstall` 后自然指向新版本)
    for _p in _pfxs:
        _cand.append(os.path.join(_p, "opt", "wchat", "libexec", "venv", "bin", "python"))
    # 升级后"新 Cellar 已装好、但本进程仍指着旧版本" —— 挑一个存在的版本目录用
    import glob as _glob
    for _p in _pfxs:
        _cand.extend(sorted(_glob.glob(os.path.join(
            _p, "Cellar", "wchat", "*", "libexec", "venv", "bin", "python")),
            reverse=True))
    _cand.append("/usr/bin/python3")
    try:
        from wchat_py.bootstrap import _suitable
    except Exception:
        _suitable = None
    _first_ok = ""
    for c in _cand:
        if not c:
            continue
        if _suitable is not None:
            if not _suitable(c):
                continue
        elif not os.path.exists(c):
            continue
        # 解释器能跑还不够:它必须能 import openai,否则子进程会误报"缺依赖"
        if _can_import_openai(c):
            return c
        if not _first_ok:
            _first_ok = c
    return _first_ok or exe or "python3"


def _sync_runtime(s):
    """把本轮 usage 回填活会话;首轮生成对话标题(与 bash 一致)。"""
    try:
        s.last_prompt_tokens = int(os.environ.get("WCHAT_LAST_PROMPT_TOKENS") or 0)
        s.last_cached_tokens = int(os.environ.get("WCHAT_LAST_CACHED_TOKENS") or 0)
    except ValueError:
        pass
    if not getattr(s, "chat_title", ""):
        _t = _seam()._gen_title(s.messages_json)
        if _t:
            s.chat_title = _t
            os.environ["WCHAT_CHAT_TITLE"] = _t


def _bump_auto():
    try:
        n = int(os.environ.get("WCHAT_AUTO_APPROVALS") or 0)
    except ValueError:
        n = 0
    os.environ["WCHAT_AUTO_APPROVALS"] = str(n + 1)


def _auto_summary():
    """退出时的 auto 会话小结(与 master auto_report_exit 同形)。"""
    tier = os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or ""
    if not tier:
        return
    ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
    alog = os.environ.get("AUTO_AUDIT_LOG") or os.path.join(ct, "auto", "audit.log")
    try:
        n = int(os.environ.get("WCHAT_AUTO_APPROVALS") or 0)
    except ValueError:
        n = 0
    try:
        bn = int(os.environ.get("WCHAT_AUTO_BACKUPS") or 0)
    except ValueError:
        bn = 0
    try:
        import subprocess as _sp
        p = _sp.run(["git", "rev-parse", "--short", "HEAD"],
                    capture_output=True, text=True, timeout=5)
        rev = p.stdout.strip() if p.returncode == 0 else "(非 git 仓库)"
    except Exception:
        rev = "(非 git 仓库)"
    w = sys.stdout.write
    d, r = "\033[2m", "\033[0m"
    w("\n%s── auto 会话小结 ──%s\n" % (d, r))
    w("%s  自动放行 %d 次 · 备份 %d 份 · 档位 %s%s\n" % (d, n, bn, tier, r))
    w("%s  审计日志: %s%s\n" % (d, alog, r))
    w("%s  回滚: git diff %s 查看改动;git checkout %s -- . 复原%s\n" % (d, rev, rev, r))
    bdir = os.environ.get("WCHAT_AUTO_BACKUP_DIR", "")
    if bn > 0 and bdir:
        w("%s  备份目录: %s%s\n" % (d, bdir, r))
    try:
        from wchat_py import audit as _audit
        _audit.record(alog, "exit", tier=tier, verdict="finished",
                      approvals=n, backups=bn)
    except Exception:
        pass
    sys.stdout.flush()

def _trunc_int(key, default):
    try:
        return int(os.environ.get(key) or default)
    except (TypeError, ValueError):
        return default