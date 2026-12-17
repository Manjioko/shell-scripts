# MCP 自助安装工具实现方案

> 状态:**已完成并验收(2026-12-17)**。
> 已确认决策:新建**始终注册**工具 **`mcp_manage`**;不做自动放行(auto 一律拒绝,无启动参数绕过);`remove` 仅允许移除本工具安装且未被改动的条目(安装台账);不热加载、不自动探测。
> 现有 MCP 运行时设计见 `docs/mcp-design.md`;技能自助管理参照 `wchat_py/skill_tool.py`。

---

## 一、现状与问题

当前 wchat 的正式产品路径**不允许模型自己改 MCP 清单**:

- `mcp_admin` 只有 `status / doctor / retry / restart_daemon` 四个只读/运行态动作,明确不提供
  `add/remove/edit`;
- `toolrun._cli_admin_target()` 会识别 shell 里的 `wchat mcp add/remove`,按 `mcp_config`
  改道并拒绝,文案要求用户自己执行;
- `~/.ct/mcporter.json` 属于 P1/H6 凭据配置路径,直写也不是模型可用的正常通道;
- `-mcp add/remove` 是用户的会话内元命令,不是模型工具。

这样做有合理的安全理由:

| 对象 | 装进去的东西 | 真实风险 |
|---|---|---|
| skill | 主要是文本 | 提示词注入;模型不执行它自己的代码 |
| MCP | `command` / URL / env 占位 | 下一次会话可能由 daemon 真的启动任意本地命令,带网络、浏览器、文件系统权限;可能常驻、遥测;改变工具暴露面与常驻上下文 |

但完全让用户手敲命令行也有产品体验问题:模型已经能读懂 README / 用户需求、找参数、生成配置,
却不能给出结构化预览和一步安装。`mcp_cmd.py` 已经实现了大部分安全基础:
格式保持写入(`_dump_preserving`)、`.bak` 备份、权限 600、拒绝明文密钥、校验 server 名与
command/url、重名不覆盖、原子写、`mark_enabled()` —— 缺的是一个模型可用、带护栏的正规入口。

**结论:值得做一个类似 skill、但授权与确认更严格的 MCP 配置管理工具;绝不放开 shell 安装路径。**

---

## 二、目标与非目标

### 目标

1. 模型能自助完成"MCP 安装前预览 → 用户确认 → 写清单 → 告知下一步"的闭环,不需要用户手敲命令。
2. 复用 `mcp_cmd.py` 的配置生成/写盘安全实现,不出现两套字段校验或两套排版逻辑。
3. 工具在**新机器 / MCP 未启用 / 清单为空**时也可用(否则第一次安装根本调不到它)。
4. 默认 `preview/dry-run`,真实写入必须经过明确授权与人工确认;auto 档默认不放开。
5. 不自动执行 server 命令、不自动拉起 daemon、不在当前会话假装已连接。
6. 所有写入/拒绝/删除都进审计,支持备份恢复。

### 非目标

- 不把 MCP 清单写入做成 `run_shell_command` 可绕过的普通 shell 操作。
- 不实现 MCP server 的下载/安装依赖/自动 `npm install`/`uv` 环境管理 —— wchat 只配置
  mcporter 的启动 command/url,真正的第三方包由 server 自己按 command 运行。
- 不改变现有 `mcp_admin` 的诊断/重启逻辑,不改变 MCP 调用授权与 daemon 生命周期。
- 不做当前会话热加载新 server;不自动探测新 server。
- 不在工具层解释第三方 server 参数语义(沿用 `docs/mcp-design.md` §5.4.2:原样展示实际
  command/args,让用户判断)。

---

## 三、工具形态(推荐方案)

### 3.1 工具名与注册位置

已确认新增一个**始终注册**的静态工具 `mcp_manage`,定义放进 `wchat_py/tools_spec.json`,
处理分派放进 `toolrun.py`;`mcp_admin` 继续保留为运行态诊断/重连工具。

理由:

- 若把配置动作放进 `mcp_admin`,它当前只在 MCP 启用时动态追加 schema;新机器/MCP 关闭时
  模型看不到工具,无法完成首次安装;
- 独立工具语义清楚:配置生命周期(`mcp_manage`) vs 运行态诊断(`mcp_admin`);
- 静态工具 schema 不含会话状态,不破坏工具载荷稳定性与 prompt 前缀缓存。

> 已确认不合并进 `mcp_admin`:保持 `mcp_admin` 的运行态只读诊断契约,新工具独立常驻。

### 3.2 Action 语义

参照 `skill_tool` 的 "单工具 + action 枚举 + 默认预览":

| action | 参数 | 行为 | 授权 |
|---|---|---|---|
| `list`(默认) | 无 | 只读列出配置路径、已有 server、是否启用/当前会话是否连接 | 无需授权 |
| `install` | 见 3.3;`dry_run` 默认 true | `dry_run=true` 只校验并返回完整预览,不写盘;`dry_run=false` 实际写入 | 见 3.4 |
| `remove` | `name` | 仅允许移除本工具安装且未被修改的 server(台账校验);写前备份,返回恢复办法 | 人工确认,绝不与 install 共用授权 |

`install` 成功/失败返回都应包含:

- 预览时:将写入的路径、server 名、形态(http/stdio)、**完整 command+args 或 URL**、
  env/header 的键名与 `${VAR}` 占位/字面值标记(不泄明文值)、是否重名、当前是否已有同名项;
- 预览末尾明确提示:"以上未落盘;请原样转述给用户确认,确认后再用同一参数传
  `dry_run=false`";
- 实际写入后:备份路径、`本会话不会自动连接新 server;请退出后重开 wchat,或运行
  wchat -mcp=<name> 验证`(与本仓库 `skill` 落盘后的生效时机口径一致:本会话不重建工具 schema)。

### 3.3 输入字段

支持两种来源,统一收敛到 `mcp_cmd._entries_from_json` / `build_entry`:

1. **结构化字段**(常用):
   - 必填:`name`;以及 `url`(http 形态)或 `command`(stdio 形态),两者二选一;
   - 可选:`args`(字符串数组)、`env`(对象)、`headers`(对象)、`description`、`allowed_tools`(数组);
   - `dry_run`(bool,install 默认 true)。
2. **原始 JSON 片段**(兼容从 README/别家程序复制):
   - 可选 `json` 字段接受现有 `mcp_cmd._entries_from_json` 的三种形状:
     整份 `{"mcpServers": {...}}` / 单条带 `name` / 单条不带 `name` + 顶部 `name`;
   - 保留条目中的额外字段(如 lifecycle/idleTimeoutMs),不丢用户配置。

无论哪种来源,都必须先走现有校验:

- server 名只允许 `[A-Za-z0-9._-]+`(它会是 `mcp_call` 的 `server.tool` 前半段);
- 必须有 `command` 或 `baseUrl`/`url`,两者不能同时给;
- env/header 值若像真实密钥(`sk-...`/`ghp_...`/`AKIA...`/私钥头等)拒绝,只允许
  `${VAR}` 占位或明显非密钥值;
- 同名已存在默认拒绝,不静默覆盖(要改先让用户确认 remove 再 add);
- 清单文件不存在时按既有 `seed`/`mcp_cmd` 规则处理;清单 JSON 损坏时明确报错,不顺手覆盖;
- 行数/字段与 `mcp_cmd` 共用同一份校验,不另写一份正则。

### 3.4 授权、确认与审计

建议比 skill 更严:

- `list` / `install(dry_run=true)`:只读/纯预览,不需授权;
- `install(dry_run=false)`:
  - **非 auto 且有人确认**:通过现有 `render.confirm_block` / TUI 确认钩子弹出严格确认,
    展示完整 command/args/url 与"这条命令以后会被 daemon 自动执行"的说明;用户明确同意才写;
  - **auto 档**:一律直接拒绝(不因模型自己调工具而新增未来会执行的命令);**不做自动放行**,
    也不增加启动参数绕过人工确认;
  - **非交互环境**:拒绝(`确认不可用`),不把管道输入当作同意;
  - 每次安装/尝试/拒绝写审计记录(`kind=mcp_config`,含 action/verdict/server 名/形态/
    是否含 args,不记录 env/header 值);
  - 会话级配额:默认 5 次(环境变量 `AUTO_MAX_MCP_INSTALLS` 可调),避免模型循环装很多;
- `remove`:
  - 独立人工确认,不能复用 install 的授权;
  - **只允许移除本工具安装并记账的 server**:台账 `~/.ct/mcp/installed.json` 记录条目指纹;
    手写/seed/CLI 添加的条目、以及安装后被修改过的条目一律拒绝,让用户自己
    `wchat mcp remove`;
  - 删除前保留 `.bak`/可恢复备份并回显被删条目摘要;不直接 rm 整个配置文件。

### 3.5 复用与实现落点

- `wchat_py/mcp_cmd.py`:把 `_do_add` / `_do_remove` 中的"构建 pairs → 校验 → 预览文本 →
  写入/备份"拆成可复用纯函数/核心函数,CLI 与工具都调用同一份;
  - 保留原有 CLI 行为与测试(格式保持、`.bak`、600、重名拒、明文密钥拒、Ctrl+C 清理等);
  - 工具层返回字符串,不让 `mcp_cmd` 直接 print 到 TUI(否则抢屏/进不了 tool 消息);
- `wchat_py/tools_spec.json`:新增 `mcp_manage` 静态定义(简洁描述 + action 枚举);
- 新增 `wchat_py/mcp_manage.py`:实现 `list / install / remove`,含 dry-run 预览、严格人工确认、
  auto 拒绝、配额、审计、台账指纹校验;
- `wchat_py/mcp_cmd.py`:抽出并复用 `validate_pairs` / `preview_text` / `prepare_add` /
  `commit_config` / `prepare_remove` / 台账读写;CLI 与工具共用同一份校验/写盘;
- `wchat_py/toolrun.py`:
  - 分派 `mcp_manage` → `mcp_manage.run`;
  - `_cli_admin_target` 的 `mcp_config` 改道文案改为指向 `mcp_manage` 工具,同时保留对
    shell 的拦截;
- `wchat_py/mcp_boot.py` / `mcp_bridge.py`:确认 `mcp_manage` 不依赖 `ensure_ready()`、
  在 MCP 关闭/无配置/auto 下仍可执行 list/preview/授权检查(静态工具始终注册);
  - 写入成功后沿用 `mcp_boot.mark_enabled()`(下次交互会话按需启用),不在当前会话触发探测、
    不启动 daemon、不 `mcp_call`;
- 不改 `mcp_admin` 的现有 action 枚举与只读契约;不做 `--allow-mcp-install` 自动授权参数。

---

## 四、验证与闸门计划

新增 `tests/mcp_install_tool_test.py`(并追加到 `tests/run_gates.sh` 末尾,命名如「MCP自助安装」),
覆盖:

1. **工具存在性/静态性**:`mcp_manage` 在静态 `tools_spec` 中;MCP 关闭/无清单/auto 下仍可见;
   描述不含动态状态,工具字节稳定。
2. **预览不落盘**:`action=install` 默认 `dry_run=true` 返回完整 command/args/url、env 键名但不泄
   字面值,清单文件一字节不变;结构化与 `json` 两种输入都可预览。
3. **实际写入**:
   - 在测试的非 auto + 确认桩下 `dry_run=false` 才写入,保留注释/缩进/键序/末尾空行/600,
     生成 `.bak`,返回下一步提示,不发任何探测/daemon 子进程;
   - 用户拒绝时不写、不回退、不改清单;非交互无确认拒绝;auto 默认拒绝;
   - 配额与审计记录断言(有/无字段,不含凭据值)。
4. **校验**:非法名、command+url 同给、空 command/url、明文密钥、坏 JSON、同名重复、超长参数
   全部拒绝且清单不变;`${VAR}` 占位通过。
5. **remove**:确认后移除、备份可恢复、auto/拒绝/非交互不改清单;台账只允许移除工具安装且
   未被修改的条目,手写/seed/CLI 条目与修改过的条目拒绝;CLI remove 同步清台账。
6. **shell 改道**:`wchat mcp add/remove` 仍被拦截,但文案指向 `mcp_manage` 工具;
   `wchat mcp list` 等只读命令不误伤;`mcp_admin` 仍无 add/remove。
7. **回归**:`mcp_cmd_test`、`mcp_admin_test`、`mcp_channel_test`、工具完整性/载荷稳定、
   全量 `tests/run_gates.sh` 无新增失败。

---

## 五、已确认决策(2026-12-17)

1. 新增**始终注册**工具,名字采用 **`mcp_manage`**;不合并进 `mcp_admin`。
2. **不做自动放行**:auto 档一律拒绝实际安装/移除;非 auto 必须人工严格确认;不增加
   `--allow-mcp-install` 之类绕过确认的参数。
3. `remove` 按推荐实现:只允许移除通过本工具安装且未被改动(指纹一致)的条目;
   用户手写/seed/CLI 添加的条目由用户自己 `wchat mcp remove`。
4. 安装/移除只改清单,不热加载、不自动探测、不启动 daemon;下次会话或用户手动
   `wchat -mcp=<name>` 验证。

---

## 六、实施记录

**2026-12-17 完成实施。**

- 新增 `wchat_py/mcp_manage.py`(`list / install / remove`):
  - `install` 默认 `dry_run=true`:校验并返回完整预览(完整 command/args/url;env/header
    仅键名与 `${…} 占位/(字面值)`),不落盘;`dry_run=false` 需非 auto + 严格人工确认;
  - auto / 非交互 / 用户拒绝 / 配额超限 / 校验失败均不写清单,并写 `mcp_config` 审计;
  - 复用 `mcp_cmd.prepare_add` / `commit_config`,保留 `.bak`、600 权限、格式/键序/缩进/末尾空行;
  - 安装成功写 `~/.ct/mcp/installed.json` 台账(条目指纹,不存 env/header 值);
    台账失败则回滚清单;写 `mcp_boot.mark_enabled()`(仅影响下次会话按需启用);
  - `remove` 校验台账存在且当前条目指纹一致;只允许删模型装且未改动的条目,需确认,
    移除后清理台账;CLI `wchat mcp add/remove` 也会清掉同名残留台账;
  - 不调用 `mcp_bridge` 探测/daemon(闸门打桩抛异常仍可成功安装)。
- `wchat_py/mcp_cmd.py`:抽出 `preview_text` / `validate_pair(s)` / `prepare_add` /
  `commit_config` / `prepare_remove` / `read_raw` / `restore_raw` 及台账函数,CLI 与本工具共用。
- `wchat_py/tools_spec.json`:新增静态 `mcp_manage` schema(entry 16 个静态工具)。
- `wchat_py/toolrun.py`:分派 `mcp_manage`;shell `wchat mcp add/remove` 改道文案指向
  `mcp_manage`(保留下次会话执行风险与既有搜索锚点)。
- 测试与闸门:
  - 新增 `tests/mcp_manage_test.py` 67 条,追加闸门「MCP自助安装」;
  - 更新 `tests/mcp_cmd_test.py`(静态 `mcp_manage` 在 MCP 开关下始终可识别)、
    `tests/mcp_channel_test.sh`(关闭时不含动态 mcp_* 但含静态 mcp_manage)、
    `tests/py_tools_test.sh`(静态工具数 16→15/17)、`tests/tools_complete_test.py`、
    `tests/toolui_test.py`。
- 实测结果:
  - `mcp_manage_test.py` 67/67
  - `mcp_cmd_test.py` 62/62
  - `mcp_admin_test.py` 57/57
  - `mcp_channel_test.sh` 134/134
  - `py_tools_test.sh` 9/9
  - `toolui_test.py` 141/141、`tools_complete_test.py` 20/20、`py_tools_stable_test.py` 13/13
  - 全量 `FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` → `pass=92 fail=1 skip=1`
    (新增 `MCP自助安装` 67/67 绿;唯一失败仍是既有 `.scratch/proto_v4.py` 触发的
    `Python版本` 环境项,与本次改动无关)。
- 用户要求**暂不发版本**:本次只完成实现/测试/文档,未改 `wchat_py/version.py`,
  未打 tag、未创建 Release;版本仍停在 `v0.6.39`。

