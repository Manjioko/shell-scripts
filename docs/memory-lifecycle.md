# 项目记忆(memory)生命周期修复方案

> 前情:上一轮体检与 P1–P3 见 `docs/memory-review.md`。
> 状态:**已完成并验收**(2026-12-17;实施记录见第六节)。

---

## 一、背景:为什么"记着记着就写不进去"

当前实现把项目记忆当成"只增不减的索引":

- `~/.ct/memory/<项目键>/MEMORY.md` 是常驻 system 的索引,一行一条;
- `topics/*.md` 是按需读的详情;
- 模型工具只有 `list / append / read / rewrite`;
- 索引上限写死 `60 行 / 4096 字节`,超限直接报错。

本机实测暴露的问题不是个例,而是设计缺口:

| 现象 | 实测/代码证据 |
| --- | --- |
| 索引很快写满 | `shell-scripts` 32 条 / 4070 / 4096 字节(99.4%);`sbux-...` 26 条 / 3993 字节 |
| 4KB 对中文过紧 | UTF-8 中文 3 字节/字,4KB 约 1365 个汉字;每条标题常 100~130 字节,实际容量仅约 32 条 |
| "更新"反而增加条目 | `add(..., topic=...)` 只覆盖 `topics/*.md`,仍在 `MEMORY.md` 末尾追加新行;临时实测第一次 1 行,带 topic 更新后变 2 行相同索引 |
| 模型没有维护手段 | 工具只有 `append` 和整份 `rewrite`,没有单条 `update` / `forget`;注入提示只教"追加一条" |
| 满载只剩复杂出口 | 报错让模型 `rewrite` 整份索引,要求模型重写全部条目;模型通常只能向用户报告"索引满了" |
| 写入有半成品风险 | `add()` 先写 topic 文件,最后才写索引;索引超限时已落盘的 topic 文件变成孤儿 |
| CLI 危险且不一致 | `prune --apply` 直接 `os.remove`,且未过滤仍被索引引用的 topic,与提示里的"只移 `.trash`"不符;`remove` 只删 topic 不动索引,留下悬空引用 |

结论:**硬上限与"不静默截断"本身是对的;错在写入路径只支持追加,缺少更新/遗忘/安全维护,以及 4KB 预算对中文实际场景过小。**

---

## 二、目标与非目标

### 目标

1. 记忆是一个**有预算的活集合**:支持单条原地更新、单条遗忘、满载可操作。
2. 保留已有好设计:按 git 根隔离、索引+topics 两层、注入边界声明、拒收凭据、路径越界校验、进程内工具写、超限不静默截断。
3. 把默认预算调到业界合理范围,同时保留 `MEMORY_LINES` / `MEMORY_BYTES` 环境覆盖。
4. 所有写操作不留下半成品:索引超限或校验失败时,不能多出孤儿 topic 或被改坏的索引。
5. CLI 与模型工具口径统一:删除/遗忘都进 `topics/.trash/` 可恢复,不再直接 `rm`。
6. 提示词和工具描述教模型真正维护记忆,而不是只会 `append`。

### 非目标

- 不改记忆文件格式(仍是 `MEMORY.md` 一行一条 + `topics/*.md` frontmatter)。
- 不做后台自动摘要/语义合并(会破坏细节;更新/遗忘由模型或人显式触发)。
- 不自动迁移/重写用户既有记忆内容;现有文件保持可读,新预算下自然有大量余量。
- 不引入向量数据库或外部分词;查重继续用现有的精确归一 + 字符 bigram Jaccard。

---

## 三、方案设计

### 3.1 预算:60 行 / 4KB → 200 行 / 25KB

对标业界(Claude Code memory 常驻索引 `MEMORY.md` 的加载上限为 **200 行 / 25KB**),
原来 `60 行 / 4096 字节` 过于保守,且与中文实际单行体积不匹配:

- `DEFAULT_LINES = 200`
- `DEFAULT_BYTES = 25 * 1024 = 25600`
- 环境变量 `MEMORY_LINES` / `MEMORY_BYTES` 继续可覆盖(测试与特殊环境不受影响)。
- 理由:25KB 在 128K+ 上下文下约占 6~8k tokens 上限,仍远小于上下文预算;
  而 4KB 连 32 条中文摘要都放不下,频繁触发"写不进去"。
- 仍保持**硬上限 + 超限报错不静默截断**,超出时提供可执行淘汰建议;
  注入时对历史超限文件仍只截取并在尾部明示未加载条数(原防御逻辑保留)。

### 3.2 工具动作语义:append 真正 upsert,新增 update / forget

`memory` 工具 action 枚举扩展为:
`list / append / read / update / forget / rewrite`

| action | 语义 |
| --- | --- |
| `list`(默认) | 列出索引、行数/字节数上限及**剩余字节**;接近上限时给出提示 |
| `append` | 新增一条;若与已有条目重复/近似,或 `topic` 命中已有条目,则**原地更新该条**,不追加第二行 |
| `read` | 按 topic 名或标题读详情(保持原行为) |
| `update` | `topic` 定位已有条目(接受 topic 名或标题);可选 `title` / `kind` / `body` 覆盖;索引行**原地替换**,详情文件元数据同步更新,不增加条目数 |
| `forget` | `topic` 定位已有条目(接受 topic 名或标题);从索引移除该条,并将详情文件移入 `topics/.trash/`(可恢复);返回释放字节数 |
| `rewrite` | 保留整份重写作为批量整理逃生口;超限仍拒绝,悬空引用仍警告 |

细节:

- 定位已有条目统一支持:显式 topic 名(可带 `.md`)或索引标题;匹配优先 topic,其次精确标题。
- 原地更新时保留原条目的 topic 展示方式(自动 slug 的不强塞 `(topic)`),避免索引行变长;
  若改标题,详情文件的 `title:` frontmatter 一起改,保证按标题仍能找到详情。
- `update` 的 `body` 省略时保留原详情正文,只更新 frontmatter 的 `type/title/modified`;
  提供 `body` 时整篇重写。
- `forget` 后若索引为空,索引保持空文件(注入返回空串,不占 system 预算)。
- `forget` 若详情文件仍被索引里其他条目引用,不移动文件,只移除当前索引行,避免破坏别人。
- `append` 带 `topic` 时命中已有条目的规则:
  - 若 `topic` 精确命中已有显式 topic;或标题/近似标题命中已有条目(沿用原 A10 语义),
    则视为更新该条(原地替换),不再追加重复行;
  - 若完全新条目且给了 `topic` 没给 `body`,继续拒绝悬空引用(原兜底保留)。

### 3.3 满载与错误消息:给可执行出口

- `_write_index` 仍抛 `MemoryError_`,不截断、不静默丢条目。
- 错误消息带:超限后的字节数/行数、当前上限、需要释放字节数、前 3 条淘汰候选。
- 每条候选直接给出可复制的调用键:`action=forget topic=<topic或标题>`、约省字节数、原因;
  并说明也可用 `action=update` 缩短/合并标题,或 `action=rewrite` 整份重写。
- 旧测试要求的「建议淘汰对象 / 省 xB / 从未被读过 / rewrite」等语义保留。
- `list` 输出增加到类似:
  `项目记忆 32 条(索引 32/200 行,4070/25600 字节,剩 21530 字节):...`
  让模型在写之前就知道余量。

### 3.4 写操作一致性(不留半成品)

- 抽出索引校验函数:先计算新索引行/文本并校验上/下限,通过后才写 topic 文件。
  - `append` / `update` 超限时不再留下新建/被覆盖的 topic 文件。
- topic 写盘用临时文件 + `os.replace` 原子替换;索引同样原子写。
- 若 topic 写盘后索引写盘异常:更新操作恢复旧 topic 内容(或删除新建文件)后重新抛错。
- 校验失败(非法 kind、超长 body、凭据、悬空 topic)均先于任何磁盘写入。

### 3.5 CLI 安全与口径统一

- 新增统一 `_move_topic_to_trash` 助手:目标 `topics/.trash/`,重名加 `.N` 后缀,不覆盖。
- `prune [天数] [--apply]`:
  - 只挑 `modified` 早于 N 天**且索引不可达**的 topic(可达口径复用 `_reachable_topics`,
    包含显式 topic 与按标题模糊匹配,不能只看显式 topic 集合);
  - 默认只列;`--apply` 只移到 `.trash/`,不 `os.remove`;
  - 仍被引用的 topic 永远不删除/不移动。
- `remove <名>`:
  - 若名字命中索引条目,移除索引行(与 `forget` 同语义);
  - 再把对应 topic 文件移到 `.trash/`;
  - 若只是无索引的孤儿 topic 文件,也移 `.trash/` 而非直接删除。
- `cleanup --apply` 复用同一 `.trash` 助手,保持既有行为与测试路径兼容。
- `_evict_hint` 不再错误建议 `prune --apply` 腾索引空间;指向 `action=forget` / `update` / `rewrite`。

### 3.6 提示词与工具描述

- `wchat_py/memory.py:injection()`:
  - 查:保持 `action=read` + 标题/topic 指路;
  - 存:改成"先看是否已有同类;同类用 `action=update`(或 append 带 topic)原地更新,
    确实新才 append;过时/错误用 `action=forget` 移进 `.trash`;索引满先 update/forget
    腾空间再写";
  - 保留"边界声明"、代码/README 能读出来的不要存等约束,以及旧测试依赖的
    `memory` / `现象` 关键词。
- `wchat_py/tools_spec.json` 的 `memory` 工具:
  - description 同步生命周期用法;
  - `action` enum 增加 `update`、`forget`;
  - 参数说明补充 `topic` 对 update/forget 也是定位键、`title/kind/body` 对 update 是可选新值。
- `fill_stubs` 的占位详情提示从旧 `append topic=` 改为 `update topic= body=`(语义更准确)。

---

## 四、实施步骤(按序执行)

- [x] **Step 1:方案文档**:落盘 `docs/memory-lifecycle.md`(本文件),写清问题/设计/验收。
- [x] **Step 2:预算与校验基础**:
  - `DEFAULT_LINES=200`、`DEFAULT_BYTES=25600`;更新文件头注释/常量注释;
  - 抽出 `_validate_index_text`(或等价)供先校验后落盘使用;
  - topic 原子写/读旧内容/恢复助手。
- [x] **Step 3:生命周期写路径**:
  - 实现条目定位 `_locate_entry_entries`、原地更新 `_replace_index_line`、遗忘与 `.trash` 移动;
  - 修 `append` 带 topic 的 upsert;新增 `update` / `forget` 业务函数;
  - `_write_index` 超限消息与 `_evict_hint` 升级为可执行 `action=forget/update` 清单;
  - 事务顺序:先校验索引 → 再 topic → 再索引;失败恢复。
- [x] **Step 4:模型入口与提示**:
  - `_tool_run` 接入 `update` / `forget`(含参数校验、清晰错误、未知 action 枚举);
  - `_fmt_list` 显示剩余字节/接近上限提示;
  - `injection()`、`tools_spec.json`、`fill_stubs` 文案同步。
- [x] **Step 5:CLI 安全修复**:
  - `prune` 只处理不可达旧 topic,`--apply` 移 `.trash/`;
  - `remove` 同步移除索引行并移 `.trash/`;`cleanup` 复用 `.trash` 助手;
  - help/输出文案更新。
- [x] **Step 6:测试与闸门**:
  - 更新 `tests/memory_review_test.py` A10(upsert 不增行、body 真的更新);
  - 新增 `tests/memory_lifecycle_test.py` 覆盖下方验收项,并追加到 `tests/run_gates.sh` 末尾(闸门名「记忆维护」);
  - 跑 `memory_test`、`memory_review_test`、`memory_lifecycle_test`、相关全量闸门;
  - 实测本机 `~/.ct/memory/shell-scripts-a44444d3/MEMORY.md` 在新预算下的余量(只读,不改用户内容)。
- [x] **Step 7:收尾**:
  - 更新本文状态/实施记录/实测数据;必要时更新旧 `docs/memory-review.md` 的后续指引;
  - 提交并发布 patch 版本(按仓库发版流程)。

---

## 五、验收标准

1. **预算**:默认上限为 200 行 / 25600 字节;`MEMORY_LINES` / `MEMORY_BYTES` 覆盖仍生效;
   本机 32 条 4070 字节的 `shell-scripts` 索引占用约 16%,不再接近满载。
2. **原地更新**:`action=update` 修改标题/kind/body 后索引条数与字节不增加(不产生重复行),
   topic frontmatter 的 `type/title/modified` 与正文同步更新,`read` 能读到新内容。
3. **append upsert**:已有条目上 `append` 带 topic 只替换原行,不追加第二行;新条目正常追加。
4. **遗忘**:`action=forget` 移除目标索引行,详情文件进入 `topics/.trash/` 且内容完整;
   其他条目不受影响;未知目标报错且不改磁盘;共享详情文件不被误移。
5. **满载可恢复**:索引接近/达到上限时 `append` 报错含可执行 `action=forget topic=...`
   候选与释放字节数;按候选 `forget` 后重试 `append` 成功;`rewrite` 超限仍报错且不写坏索引。
6. **无半成品**:超限/校验失败的 `append` / `update` 不新增或覆盖 topic 文件、不改坏索引。
7. **安全**:非法 kind、超长标题/正文、凭据、路径逃逸在写入前被拒且状态不变。
8. **提示一致**:注入串与 `memory` 工具 schema 明确教 update/forget/满时维护;
   旧边界声明与查/存约束保留。
9. **CLI 安全**:`prune --apply` 不碰仍可达 topic,旧不可达 topic 只进 `.trash/`;
   `memory remove` 同时移除索引行且文件只进 `.trash/`,不再直接 rm。
10. **回归绿**:`memory_test`、`memory_review_test`、新增 `memory_lifecycle_test` 全过;
    相关既有测试与全量闸门无新增失败。

---

## 六、实施记录

**2026-12-17 完成实施。**

### 改动点

- `wchat_py/memory.py`
  - 默认预算 `DEFAULT_LINES=200` / `DEFAULT_BYTES=25*1024`(25600),保留
    `MEMORY_LINES` / `MEMORY_BYTES` 环境变量覆盖;
  - 抽出 `_check_index_limits` / `_write_index_data` / `_write_topic_atomic` /
    `_snapshot_file` / `_restore_file`:先校验新索引上限,再原子写 topic,再原子写索引;
    索引写失败恢复 topic 快照;超限失败不再留下孤儿 topic;
  - 新增 `update_entry`(`action=update`):按 topic 名或标题定位,原地替换索引行并合并
    历史重复行,保留旧正文(未给 body 时只同步 frontmatter 的 type/title/modified);
  - 新增 `forget`(`action=forget`):移除索引行,详情文件经 `_move_topic_to_trash`
    移进 `topics/.trash/`(重名加 `.N`);若详情文件仍被其他条目引用则不移动;
  - `_add_entry` / `add`:带 `topic` 命中已有 topic 或已有标题(精确/近似)时改为原地更新,
    不再追加重复索引行;新条目先校验索引上限再写 topic;
  - `_evict_hint` 升级为可执行清单:`action=forget topic=<key>` + 省字节数 + 需释放字节数,
    并提示 `action=update` / `action=rewrite`;删除错误的 `prune --apply` 建议;
  - `eviction_candidates` 支持索引仅 1 条时的淘汰建议;
  - `_fmt_list` 增加剩余字节与接近上限提示;`injection` / 错误提示 / `fill_stubs` 文案改为
    教 update/forget 与满时先腾空间;
  - CLI:`prune` 只处理索引不可达的旧 topic,`--apply` 只移 `.trash/`;`remove` 命中索引时
    同步移除索引行,否则移走孤儿文件,一律不直接 rm;`cleanup_apply` 复用 `.trash` 助手。
- `wchat_py/tools_spec.json`:memory `action.enum` 增加 `update`、`forget`,description 与
  topic/kind/title/body 参数说明同步生命周期用法。
- `tests/memory_test.py`:rewrite 超限测试改为基于新默认行数(验证默认预算确实生效)。
- `tests/memory_review_test.py`:A10 增加原地更新不增行、正文生效断言。
- 新增 `tests/memory_lifecycle_test.py`(51 条)并在 `tests/run_gates.sh` 末尾追加闸门
  「记忆维护」。

### 实测与验收

- `python3 tests/memory_test.py` → `RESULT total=47 pass=47 fail=0`
- `python3 tests/memory_review_test.py` → `RESULT total=47 pass=47 fail=0`
- `python3 tests/memory_lifecycle_test.py` → `RESULT total=51 pass=51 fail=0`
- `bash tests/run_gates.sh 记忆` → `pass=3 fail=0`(项目记忆 / 记忆改进 / 记忆维护)
- 预算验证:本机只读检查 `shell-scripts` 索引由 4070/4096(99.4%)降到
  **4070/25600 字节(15.9%)**,32/200 行,剩余 21530 字节;未改动用户真实记忆内容。
- 额外回归:`py_tools_stable_test.py` 13/13、`tools_complete_test.sh` 19/19。
- 旧行为兼容验证:同标题无 topic append 仍被拦且提示 update(不覆盖旧内容);带 topic
  append 原地更新;rewrite 超限拒绝且不写坏索引;凭据/非法 kind/超长/路径逃逸仍在写盘前拒。
- 全量闸门:`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` → `pass=91 fail=1 skip=1`
  (`记忆维护` 51/51 绿;唯一失败仍是既有 `.scratch/proto_v4.py` 触发的 `Python版本` 环境项,
  与本次改动无关)。随 `v0.6.39` 发布。
