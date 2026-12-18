# 项目级与全局技能(skill scopes)实现方案

> 状态:**已完成并验收**（2026-12-18;实施记录与验收结果见第七节)。
> 关联文档:`docs/skills-budget.md`(清单预算)、`docs/memory-lifecycle.md`(项目记忆)。

---

## 一、背景:skill 目前只有单一全局目录

现状与问题:

| 维度 | 现状 | 问题 |
| --- | --- | --- |
| 扫描/注入 | 只扫 `~/.ct/skills/`(`SKILLS_DIR_DEFAULT`) | 项目专属技能只能混进全局,所有项目都看到 |
| 目录覆盖 | `SKILLS_DIR` 可整体指向另一个目录 | 二选一:指向项目就看不到全局技能,且是外置校验模式 |
| `read_skill` | 只在一个目录里 `<name>/SKILL.md` | 无法按项目优先级解析 |
| `skill` 工具 / CLI / `/skill` | 全部默认写全局 `~/.ct/skills/` | 从项目对话提炼的流程也污染全局 |
| 统计 | `skill-reads.json` 只按技能名记 | 同名项目/全局互相污染,降级排序失真 |
| memory 对比 | memory 已按最近 git 根算 `project_key`,隔离到 `~/.ct/memory/<key>/` | skill 缺少同样的项目识别 |

结论:skill 应当区分 **项目级(project)** 与 **全局级(global)**,并且是**两层合并**,
不是用项目目录替代全局目录。

---

## 二、目标与非目标

### 目标

1. 支持两个作用域同时生效:项目技能 + 全局技能。
2. 项目归属与 memory **共用同一把钥匙**:最近 git 根 + `project_key()`;
   在仓库子目录打开也落到同一个项目,不同项目互不污染。
3. 注入时合并展示并标清作用域;同名时项目优先覆盖全局;两者共享同一份预算。
4. `read_skill` 按项目 → 全局解析,找不到时一次性说清查过哪些目录。
5. 写侧(`skill` 工具、`wchat skills` CLI、`/skill`)支持 scope,审计与台账记录 scope。
6. 读写统计按 scope + project_key 区分,避免同名技能互相影响降级排序。
7. 保持历史存档剥离、旧单目录 API、既有 `~/.ct/skills` 结构完全兼容。

### 非目标

- 不默认扫描仓库里的 `.wchat/skills`、`.claude/skills` 等目录(避免脏工作区与
  打开陌生仓库时自动注入不可信指令;如未来支持,应作为显式开关的只读发现项)。
- 不把现有全局技能自动迁移进项目,也不搬家已有 `~/.ct/skills/`。
- 不改变技能正文格式(SKILL.md frontmatter)与两段式懒加载模型。
- 不新增第二个工具定义(`skill` 仍是单工具 + action + scope 参数,避免常驻工具 token 增长)。

---

## 三、目录与项目键

### 3.1 路径

| 作用域 | 路径 | 说明 |
| --- | --- | --- |
| 全局 | `~/.ct/skills/` | 兼容旧行为;`SKILLS_DIR_DEFAULT` 仍可覆盖 |
| 项目 | `~/.ct/project-skills/<project_key>/` | 项目技能根可用 `PROJECT_SKILLS_HOME` 覆盖 |

`project_key` 来自新模块 `wchat_py/project.py`(memory 的 `project_key()` / `_project_root()`
改为薄包装调用它,避免两份归属算法漂移):

- 从 `WORK_ROOT`(缺省 cwd)向上找最近的 `.git`(目录或 worktree 文件),找到即为项目根;
- 不在仓库里则退回工作根本身;
- key = `<basename>-<sha1(项目根真实路径)[:8]>`。

为什么项目技能也放 `~/.ct/` 而不是仓库内:与 memory 的设计一致 —— 不污染用户 git 工作区,
不在陌生仓库里自动读取可被提交者控制的指令文本,并与现有审计/硬墙边界同源。

### 3.2 作用域解析

`wchat_py/skill.py` 提供单一真源 helper:

- `normalize_scope(raw, default="global")` → `"project" | "global"`(接受中文别名,非法值报错);
- `global_skills_dir()` / `project_skills_dir(root=None)` / `skills_dir_for(scope, root=None)`;
- `skill_scope_dirs(root=None)` → 固定返回 `[(project, dir), (global, dir)]`(同目录去重)。

---

## 四、注入、读取与预算

### 4.1 扫描与合并

`injection_report()` 不传 `skills_dir` 时进入**分层模式**:

1. 同时扫描项目目录与全局目录(各自不限条数先取出);
2. 按技能名合并:同名时**项目覆盖全局**,被覆盖的全局条目记入 `shadowed` 供诊断,
   不重复注入;
3. 排序键:作用域优先级(项目在前) → 使用统计(可信时:读过的优先) → mtime 降序;
4. 统一按 `SKILL_MAX_INJECT` 截断,再按同一份 `SKILL_LIST_BUDGET_TOKENS` 分配描述预算:
   项目技能先保留描述,预算不足的项目/全局条目都显式进入 `degraded` / `dropped`。

兼容:显式传 `skills_dir` 给 `injection_report()` / `scan_skills()` 仍按旧的**单目录模式**运行,
输出格式(`- name: desc`、标题/引导语)保持原样,不扫描用户其他目录。

### 4.2 注入文本格式(分层模式)

- 保留原有标记前缀 `## 可用技能列表(Skills`(`SKILLS_MARK` 不变,历史存盘剥离照旧);
- 引导语增加一句:
  `方括号是作用域:[项目] 仅当前项目、优先覆盖同名[全局];调用 read_skill 时只传技能名。`
- 每行形如:
  - `- [项目] my-skill: 本项目专属流程`
  - `- [全局] git-commit-style: 通用提交风格`
- 计数/预算回执仍然诚实:降级只给名字、完全省略、预算装不下都会在注入串与启动 stderr 说出。

### 4.3 `read_skill`

- 新增 `read_skill_scoped(name, root=None, read_max=None, external=None)`:
  按 `skill_scope_dirs()` 项目→全局依次查 `<dir>/<name>/SKILL.md`;命中即读,返回里带
  `scope` 与 `root`;正文前增加 `作用域: 项目/全局` 一行;读取失败报错列出查过的两个目录。
- 路径白名单(`/`、`..`)、外置符号链接拒绝规则与单目录版本共用同一实现
  (`_skill_name_error` + `_read_one_skill`),不会出现"列表挡住但读取绕过"。
- `toolrun` 的 `read_skill` 改走 `read_skill_scoped`。
- 旧 `read_skill(name, skills_dir, read_max, external)` 保留为单目录兼容入口。

### 4.4 使用统计

`~/.ct/usage/skill-reads.json` 扩展(旧文件兼容,缺字段按空处理):

```json
{
  "since": 1760000000.0,
  "counts": {"global-skill": 3},
  "project_counts": {"<project_key>": {"project-skill": 2}}
}
```

- 读项目技能只记 `project_counts[project_key][name]`;
- 读全局技能记 `counts[name]`(跨项目共享);
- 降级排序时项目条目查项目计数、全局条目查全局计数,同名不再互相污染;
- `/u`(`session.usage_lines`)展示 项目/全局 技能数与读过次数。

---

## 五、管理入口(写侧)

### 5.1 统一约定

- 作用域参数名统一为 `scope: "global" | "project"`(CLI 额外支持 `--project` / `--global` / `--scope`)。
- **install 默认 global**(保持旧行为,避免把通用技能误装进当前项目);项目安装必须显式指定。
- **info / update / remove** 若未传 scope:先找项目,再找全局(与注入/读取的项目优先一致);
  若两个作用域同名并存,`action=list` 会明确标出,模型/用户可显式传 scope 定位。
- 落盘校验(预览、描述预算、体积/文件数、软链解引用、防逃逸、已存在拒绝、`.bak-*` 备份、
  `.source.json` 逐文件 sha256、移入 `.trash` 不真删)全部复用,作用域只改变目标根目录。
- `.source.json` 增加 `scope`;项目技能额外记录 `project_key`。
- 审计(`kind=skill`)记录 `scope`,项目作用域附带 `project` 键。

### 5.2 各入口

| 入口 | 行为 |
| --- | --- |
| `skill` 工具 | `install/update/remove/list/info` 接受 `scope`;`list` 省略 scope 时同时列项目与全局,标明作用域、第三方/随包/手写、本地改动;`install` 预览文本显示作用域与目标路径;update/remove 只作用于目标作用域目录 |
| `wchat skills add` | `--project` / `--global` / `--scope project|global`;默认全局;预览 `plan()` 显示作用域与目录;多技能 `_format_many` 同样显示作用域 |
| `wchat skills remove` | `--project` / `--global`;默认全局;全局找不到但项目存在时提示加 `--project` |
| `wchat skills`(列表) | 默认分「项目技能」「全局技能」两段列出(项目在前),显示来源与本地修改 |
| `/skill` / `-skill` | 缺省:当前在 git 仓库内 → **项目级**,仓库外 → 全局;草稿确认前打印作用域与目标路径;支持 `/skill project` / `/skill global`(及 `-skill=project|global`)显式指定 |
| `wchat skills --seed` | 仅向全局播种随包技能(不变) |

写 `/skill` 的落盘由 `skill.save_user_skill()` 统一按作用域路径写入,与安装/读取共用路径解析。

---

## 六、安全、兼容与切换

1. **历史存档**:`SKILLS_MARK` 不变,`session.save_history` 仍整体剥离技能注入段;
   加载历史/重建 system 时按当前项目重新注入最新分层列表。
2. **切换工作目录**:TUI 的 `on_workdir_change` 已会调用 `_system_prompt_text()`;
   项目技能目录与项目键每次调用实时解析,切目录后自动切换到新项目技能,旧项目技能不残留。
3. **外置/软链校验**:`SKILLS_DIR_EXTERNAL=1` 时分层扫描与 scoped 读取同样跳过/拒绝软链条目;
   路径 `name` 白名单仍只允许纯技能名。
4. **工具描述静态性**:`tools_spec.json` 的 `skill` 工具描述不写会话状态
   (不出现"已列/当前有/本次会话可用/个技能可用"),避免破坏前缀缓存。
5. **不引入仓库内自动发现**:当前不会因为 `cd` 到某个仓库就读取仓库内任意技能目录;
   项目技能都在 `~/.ct/project-skills/` 下,由用户/安装入口落盘。

---

## 七、实施记录与验收

### 7.1 实施清单

| 文件 | 改动 |
| --- | --- |
| `wchat_py/project.py`(新增) | 抽出 `work_root` / `project_root` / `in_git_project` / `project_key` 单一真源;memory 改为薄包装委托 |
| `wchat_py/skill.py` | 作用域路径 helper、分层扫描合并、项目优先预算、作用域标记注入、`read_skill_scoped`、`save_user_skill`、按 scope/project_key 分桶的读统计;旧单目录 API 签名/输出兼容 |
| `wchat_py/skill_tool.py` | `skill` 工具的 `scope` 参数、项目/全局 list、info/update/remove 的项目优先解析、`.trash` 按目标根、审计带 `scope`/`project` |
| `wchat_py/skillinstall.py` | `plan` / `install_one` / `preview_and_install` / `_install_many` 支持 scope;CLI `--project` / `--global` / `--scope`;`.source.json` 记录 scope/project_key;remove 按目标根 |
| `wchat_py/seed.py` | `skills_status(root=None)` 支持项目目录;`wchat skills` 列表分项目/全局两段 |
| `wchat_py/toolrun.py` | `read_skill` 工具改走 `read_skill_scoped` |
| `wchat_py/repl.py` / `cmdline.py` | `/skill`(及 `-skill`)支持缺省作用域(仓库内项目、仓库外全局)与显式 `project/global`;草稿显示作用域路径 |
| `wchat_py/helptext.py` / `wchat_py/tools_spec.json` | 帮助与工具描述说明项目/全局作用域与 `scope` 参数(描述保持静态) |
| `wchat_py/session.py` | `/u` 展示项目/全局技能数及读过次数 |
| `tests/skill_scope_test.py`(新增) / `tests/run_gates.sh` | 新增「技能作用域」闸门并追加到套件末尾 |

### 7.2 验收结果

- `python3 tests/skill_scope_test.py`: **52/52 通过**
  - 项目键与 memory 一致、同名不同仓隔离、子目录共用;
  - 分层注入合并/同名项目覆盖/`shadowed` 诊断/`max_inject` 与预算下项目优先/切 WORK_ROOT 不残留;
  - `read_skill_scoped` 项目→全局解析、toolrun 接线、非法名拒绝;
  - `project_counts` 与全局 `counts` 隔离;
  - CLI `add --project` / 两段列表 / `remove --project` 进项目 `.trash` / dry-run 预览;
  - `skill` 工具 install/list/info/remove 的 scope 行为与审计字段;
  - `/skill` 缺省与显式作用域、`save_user_skill` 落盘路径;
  - 旧显式单目录注入/读取格式兼容。
- 既有相关闸门回归全部通过:
  - `tests/skill_install_test.py` 64/64、`tests/skill_install_tool_test.py` 62/62、
    `tests/skill_budget_test.py` 28/28、`tests/subcmd_test.py` 47/47、
    `tests/py_skill_test.sh` 30/30、`tests/skills_dir_test.sh` 全通过;
  - `tests/memory_test.py` 47/47、`tests/memory_review_test.py` 47/47、
    `tests/memory_lifecycle_test.py` 51/51;
  - `tests/cmdline_test.py` 69/69、`tests/repl_test.py` 49/49、
    `tests/toolui_test.py` 141/141、`tests/tools_complete_test.py` 20/20、
    `tests/toolargs_test.py` 48/48、`tests/history_list_test.py` 22/22、
    `tests/session_test.py` 140/140、`tests/layout_test.py` 38/38、
    `tests/setup_test.py` 134/134、`tests/py_entry_e2e.py` 4/4、
    `tests/pkg_integrity_test.py` 15/15。
