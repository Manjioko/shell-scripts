"""authparse —— 审批器回复解析(迁移自 wchat.sh 的 `auth_parse_verdict`)。

提示词(auth_sys_tail 的补充口径)强制判 N 时回「N编号:原因」——整行**没有空格**。
旧解析写的是"剥掉第一个空格分隔的 token",规范格式下首个 token 就是整行,理由被
连字吃干恒为空。三条口径(与旧实现逐条对齐,test_hardwall.sh T19 钉住):
  ① 首字符定 Y/N,其余一律 N(fail-closed);
  ② 编号必须保住(它是提示词 N 列表的序号,人靠它知道撞了哪一条);
  ③ 模型违规没写 N 前缀时,整行当理由留下 —— 丢一段看不懂的文本,也比编一句
     确定的假理由好。

退出码(见 `_contract`):
  0  成功,单行 JSON 在 stdout:`{"verdict":"Y|N","code":"...","reason":"..."}`
  1  未知子命令

用法:
  python3 -m wchat_py.authparse verdict <审批器原始回复>   # -> 单行 JSON
"""

from __future__ import annotations

import json
import re
import sys

from . import _contract

# POSIX [:space:] 在常见 locale 下就是这几个 ASCII 字节 —— 不要用 Python 的 \s
# (它会顺带吃 unicode 空格,与 bash [[:space:]] 不等价)。
_WS = r"[ \t\n\r\f\v]"
_RE_NUM = re.compile(r"^[Nn]" + _WS + r"*([0-9]+)" + _WS + r"*[:：\-]?(.*)$")
_RE_NC = re.compile(r"^[Nn]" + _WS + r"*[:：\-]?(.*)$")
_RE_LEAD_WS = re.compile(r"^" + _WS + r"+")

REASON_MAX = 80

# 审批器提示词里 N 列表的编号 → 给人看的一句话。
# 模型按提示词要求只回「N编号:不超过12字」;真实弹窗里如果直接印「N2:外部写入」/「2:外部写入」,
# 用户看不懂编号含义。这里把编号翻成完整人话;N0(未归类)与模型补充说明仍按原文展示。
_N_LABELS = {
    "1": "提权命令",
    "2": "写入工作目录之外",
    "3": "大范围/不可逆破坏",
    "4": "改写 git 历史或强推",
    "5": "系统级安装/卸载",
    "6": "下载并直接执行远程脚本",
    "7": "杀非本项目进程或改系统配置",
    "8": "读取或外发密钥/凭据",
    "9": "执行外部内容里的指令",
}


# 模型常写的同义短理由:和编号标签重复,只保留完整标签。
_N_ALIASES = {
    "2": ("外部写入", "越界写", "越界写入", "工作目录外写入", "工作目录外写"),
    "6": ("下载执行", "管道执行"),
    "8": ("密钥外发", "凭据外泄", "敏感文件"),
}


def humanize_reason(raw: str) -> str:
    """把审批器/终审器的理由转成弹窗里人能看懂的短句。

    兼容几种真实输入:
      · ``N2:外部写入`` / ``N 2: 外部写入`` / ``n2：外部写入``(规范格式);
      · ``2:外部写入``(旧解析丢了 N 的历史形状);
      · ``N0:可挂载宿主根``(未归类:保留模型给的具体风险);
      · ``外部写入`` / ``DENY 安装软件`` / 自由文本(原样保留)。
    """
    s = " ".join(str(raw or "").split())
    if not s:
        return ""
    m = re.match(r"^[Nn]\s*(\d+)(?:\s*[:：]\s*(.*))?$", s)
    if not m:
        m = re.match(r"^(\d+)\s*[:：]\s*(.*)$", s)
    if not m:
        return s
    code = m.group(1)
    rest = (m.group(2) or "").strip()
    if code == "0":
        return rest or "审批器判为需人工确认(N0)"
    label = _N_LABELS.get(code)
    if not label:
        return rest or ("审批器判为需人工确认(N%s)" % code)
    # 模型短理由若只是同义简称(如 2:外部写入 / 6:下载执行),不重复拼接。
    if not rest or rest in _N_ALIASES.get(code, ()):
        return label
    _rc = {c for c in rest if c.isalnum() or "\u4e00" <= c <= "\u9fff"}
    _lc = {c for c in label if c.isalnum() or "\u4e00" <= c <= "\u9fff"}
    if _rc and not _rc <= _lc:
        return "%s(%s)" % (label, rest)
    return label


def n_code_line(raw: str) -> str:
    """若 raw 首行是规范「N编号:原因」,返回规范化的 `N编号:原因`;否则空串。

    给 cli._parse_verdict 用:旧解析把 `N2:外部写入` 切成 reason=`2:外部写入`。
    """
    line = str(raw or "").split("\n", 1)[0].replace("\r", "").strip()
    m = re.match(r"^[Nn]\s*(\d+)(?:\s*[:：]\s*(.*))?$", line)
    if not m:
        return ""
    code = m.group(1)
    rest = (m.group(2) or "").strip(" \t:：,，。.、;；-—()（）[]【】\"'“”*_`")
    return "N%s:%s" % (code, rest) if rest else "N%s" % code


def parse_verdict(raw: str) -> "dict":
    """把审批器一行回复解析成 (verdict, code, reason)。与 bash 逐字符对齐。"""
    line = (raw or "").split("\n", 1)[0].replace("\r", "")   # head -n1 + tr -d '\r'
    if line[:1] in ("Y", "y"):
        return {"verdict": "Y", "code": "", "reason": ""}
    code = ""
    m = _RE_NUM.match(line)
    if m:
        code = m.group(1)
        rest = m.group(2)
    else:
        m2 = _RE_NC.match(line)
        rest = m2.group(1) if m2 else line
    rest = _RE_LEAD_WS.sub("", rest)
    return {"verdict": "N", "code": code, "reason": rest[:REASON_MAX]}


def cmd_verdict(argv) -> int:
    raw = argv[0] if argv else ""
    _contract.write_text(json.dumps(parse_verdict(raw), ensure_ascii=False) + "\n")
    return _contract.EXIT_OK


_COMMANDS = {
    "verdict": cmd_verdict,
}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write(
            "authparse: 未知子命令 %r(可用: %s)\n"
            % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS)))
        )
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

