# skills/ —— 待安装的 SKILL.md 草稿

> **2026-12 变更:仓库不再随包技能**。原先的 8 个(wchat-gates-runbook /
> wchat-hardwall-exit-map / ct-home-layout / wchat-auto-precheck /
> silent-failure-triage / reproduce-before-theory / wchat-skill-writing /
> wechat-miniprogram-devtools)已移出产品,现在只存在于已安装的地方
> (通常 `~/.ct/skills/`)。发布包里这个目录只留本文件。
>
> 后果要说清:新用户装完是**零技能**状态。要用就 `wchat skills add <来源>`
> 装第三方的,或用 `skill` 工具(action=install)。`seed_skills()` 的"只补缺、
> 不覆盖"机制仍保留 —— 以后谁往这里放技能,首次运行会补进 `~/.ct/skills/`。

这里是**草稿区**:模型可以写(在工作目录内),但不生效。生效要人工挪过去:

```bash
cp -R skills/<某个技能> ~/.ct/skills/     # 装完新开会话才会被注入
```

> 为什么不让模型自己写 `~/.ct/skills/`:那是 dot 目录,写入被 H5 拦 —— 防的是
> "运行时自己长技能"。正规入口是 `skill` 工具(需人工确认 / 启动时点名授权)。
> 也别用软链接到别处:装载器对技能目录里的符号链接一律跳过(注入侧与读全文侧两处都堵)。

## 曾经随包的 8 条(现在在 ~/.ct/skills,或按需从来源重装)

| 技能 | 什么时候会救你 |
|---|---|
| `wchat-gates-runbook` | 改完代码不知道要跑哪些闸门、红了先怀疑什么、加断言后基线怎么重固化 |
| `wchat-hardwall-exit-map` | 命令被 H1–H14/P1–P3 拦下,照红条"替代:"走而不是换写法绕 |
| `ct-home-layout` | 有人想"顺手清理 ~/.ct"(已发生过一次:5 个技能被删,不可恢复) |
| `wchat-auto-precheck` | 开 `-auto`/`-st` 前确认工作根、档位、白名单、安装授权、回滚点 |
| `silent-failure-triage` | 没有报错也没有输出;套件跑到一半不出结论行 |
| `reproduce-before-theory` | 查根因时防"理论合理但没人复现" |
| `wchat-skill-writing` | 新增/修改任何技能之前 |
| `wechat-miniprogram-devtools` | 要让模型操作微信开发者工具时的总则:沙箱禁跑、登录门禁、异步任务不许重发、scene 路由 |

判断标准很硬:新会话里用自然说法问一句,看它有没有被 `read_skill` 调用过。
**长期不触发的技能只有两种下场 —— 改 description,或者删掉。**

## 装之前先校验(30 秒)

改成对手上要放进去的那份跑(把路径换成实际位置;本仓库 `skills/` 现在是空的):

```bash
for p in ~/.ct/skills/*/SKILL.md; do
  d=$(awk -F'description: ' '/^description: /{print $2; exit}' "$p")
  n=$(awk -F'name: '        '/^name: /{print $2; exit}' "$p")
  b=$(printf '%s' "$d" | wc -c | tr -d ' ')
  printf '%-30s name=%-30s desc=%3dB %s\n' "$(dirname "$p")" "$n" "$b" \
    "$( [[ -n "$n" && $b -le 200 ]] && echo OK || echo '⚠ 名字为空 或 描述会被截(上限按字节宽度算)' )"
done
```

关键坑:`SKILL_DESC_MAX=200` 走 `clip_line_width`,它按**字节宽度**计数(汉字算 3)⇒ **中文描述实际只有约 66 字**,超了从尾部砍。所以最重要信息放前 30 字,别把"不适用"写在最后。

## 配套脚本(已存在)

闸门清单已收成一条命令:`bash tests/run_gates.sh`(`--list` 看清单,`--main` 加主套件)。
`wchat-gates-runbook` 技能里写的就是它的判读规则 —— **知识留在技能里,重复劳动留在脚本里**,这条分界就是这次拆出来的。