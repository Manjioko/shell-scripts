# 回归闸门清单(名字与命令以此为准,别再凭印象编)

这轮踩的坑值得钉在纸上:上下文压缩后我凭印象造出一个从未存在的
`tests/hardwall_table.sh`,认定"517 条断言的表消失了、且从未入库",连着查了
好几轮(找文件、查 git 历史、翻备份目录、怀疑被哪个测试越界 rm),最后发现
**517 那张表就是tests/ 下的 `tests/test_hardwall.sh` 本体** —— 它的 `expect H5 '...'`
表体一直在,还有 `EXPECT_TOTAL` 专门守住"断言总数对不上就 FAIL",结论打在
`RESULT total=… pass=… fail=… expect=… src=<sha>` 这一行里。文件 tracked,
什么都没丢。所以以后:报"资产丢失"之前,先按**输出行的指纹**去 grep,不要按
记忆里的文件名去找。

| 闸门 | 命令(都用 `/opt/homebrew/bin/bash`,产品要求 bash 5+) | 我看过的真实结论 |
| --- | --- | --- |
> 基线数于 2026-08-07 从 **517 重固化为 527**:新增第十八轮 H13(写目标不可解析)6 条拦截 + 3 条反锁 + 1 条"上下文三数关系"结构锁。
> 第二十一轮再加 **8 条 H14 安装面向量**,基线 527 → **535**(5 拦 + 3 反锁:引号里的散文、卸载、使用已装工具都不许算安装动作)。
> 第二十二轮再加 **25 条**(基线 535 → **560**):9 条 R22 表行 + 2 条提取器断言 + 11 条**折叠不变量** + 2 条接线锁 +
> 1 条重名结构锁。起因是审计里 H14 命中 6 次**全是误拦**(6/6 带 heredoc、0/6 真装包):调用点把命令折成一行喂
> `hard_deny_cmd`,判据看不见行边界;而 `hd_install_tail`/`auto_install_allowed` 各有两份定义 —— 产品按 source 顺序
> 跑后一份,本表抽函数在第一个 `^}$` 就停、只测前一份,**这张表的绿当时是假的**。
> 同轮再 **+2 条**(560 → **562**):把两条**靠巧合才绿**的向量(顶层 `WORK_ROOT="$PWD"`,而作者恰好在
> `/Users/jwan/bin` 跑表)的前提就地钉成 `WORK_ROOT="$HOME/bin"`,并各配一条**反例**(根不是它 → 必须判 P3)。
> 反例是重点:只钉前提的话,下次"消红"的最短路径就是把期望放宽,反例把它堵成双向。
> 实测:仓库根与 `cp wchat.sh tests/test_hardwall.sh <别的目录>` 两处都 `562/562 fail=0`(改前别处是 560/558/2);
> 变异"把反例改成 NP"当场红 1 条。**装置防不住的**:同时删掉反例与它那行 `EXPECT_TOTAL` 仍然自洽,只能靠 review。
> ⚠ 本机现存 2 条红与判据无关,是 T23 装载口那两条(`source ./wchat.sh` 会先跑启动期代码、撞 REPL 读取):
> 看 `RESULT` 时按 `fail=2` 起算,别把它们读成回归。
> **上一条已作废(同日实测转绿)**:那两条红的真因不是"启动期代码跑一遍",而是主脚本第 44 行
> 用了那时还没定义的 `$API_KEY` —— 带 `set -u` 的夹具当场 `unbound variable` 死在口之前,现象
> 与"口没实现"一模一样(同一根因还连带红掉形状探针那道)。改法是两处:44 行 `${API_KEY:-}`、
> 无 key 的 `exit 1` 那道加 `&& -z "${_WCHAT_LIB_ONLY:-}"`(真实执行路径一字未改)。
> 现在本机基线:**全表 569/569 fail=0**、`bash tests/run_gates.sh --main` → `pass=10 fail=0 skip=0`。
> MCP 接入轮再加 **7 条**(562 → **569**):P1 路径 3 拦 + H6 命令 2 拦 + 2 反锁钉 `~/.mcporter` 前缀相似目录不误伤。
> 成对是刻意的:命令侧 `hd_re_secret_dir` 与路径侧 `hard_deny_path` 的名单是**两份实现**,只改一侧
> 就会出现"shell 拦死、read_file 放行"——本轮第一次就只改了正则,结果 4 条路径断言当场红。
> 另:T23/T25 原先把被测文件名写死成 `./wchat.sh`,对副本跑表时它们测的还是工作副本(改好了验不出),
> 现已全部改按 `$SRC_ABS`。负对照实测:从副本里删掉装载口 → T23 两条 + T25 一条立刻红。
> 那次全表跑不出 RESULT 的根因不是判据坏了,是 harness 变量抽取 `grep -vF '$('` 把 `$((…))` 算术派生
> 一起排除在外,夹具里 TOKEN_THRESHOLD/CTX_OVERFLOW_GATE 根本不存在 —— 详见该文件第 74 行注释。
> **W9(压缩/历史)收口轮**:`test_hardwall.sh` 的迁移通道开关由"默认回退桩"改为**默认生产路** ——
> 收口把 bash 回退按铁律 3 删掉后,回退桩模式对已收口模块(A2 起:authparse…)必判红;`HW_PY=0`
> 保留为调试口。同时 `mcp_channel_test.sh` 那条 `grep 'split($mark3)'`(grep 源码的旧断言,
> 铁律 5)改为**行为断言**(python `history pack` 剥第 3 刀)+ **接线断言**(`save_history` 传 `$MCP_MARK`)。
> 基线:全表 569/569、MCP 通道 130/130、`py_history` 27/27、`py_filefmt` 22/22、`py_mcp_client` 22/22、主套件全通过。
> **2026-12 全量**:`bash tests/run_gates.sh` → **run=89 pass=89 fail=0 skip=2**(skip 是主套件与需真 tty 的探针);
> 此前 8 道红已全部定位并清掉 —— 详见下方「一轮把所有闸门红清掉」那一节(含根因表与两条纪律)。
> **W7(文件类工具)收口轮**:`filefmt.read` 收口 —— `tool_read_file` 里的 bash 格式化回退删除,
> 组件不可用 → **明示"读取组件不可用"、不返回半截/错行号内容**;闸门改为语义 + 结构锁 + 工具口降级。
> **W2b(硬墙谓词)收口轮**:8 个已路由的 `hd_*`(分词/脱敏/折叠/他人家凭据/剥注释/H11 落点)收口,
> 旧 bash 回退删除;降级一律**复刻"函数整体缺席"时的既有行为、不新增放行面**;`hd_write_targets`
> 的 split 守卫加 `&& hd_split_words "$seg"` 以在降级时退空白切分(否则空目标=fail-open)。
> 基线:`py_hd` 53/53、全表 569/569。
> **W6(视觉)收口轮**:`vision_build_body`/`vision_parse_resp` 收口 —— 旧 bash jq 回退删除;
> 不可用 → build_body `rc=1`(调用方报"请求体构建失败")、parse_resp 空串(调用方判"无转述文本");
> `vision_layer_test.sh`/`vision_e2e.sh` 沙箱接 `_py_on`/`py_run` 生产路。基线:`py_vision` 25/25。
> **W12-2(`hard_deny_path`)收口轮**:`hard_deny_path` → `wchat_py/pathrule.py`(配置+会话态全经
> argv 传入);旧 bash 全量回退删除,降级=fail-closed **粗判据**(凭据/系统路径字面量前缀 + 根内放行)。
> ⚠ 两条**对 `wchat.sh` 源码的静态 grep 断言**(凭据文案出口说明、P2 名单含 `/root`)因判据迁 Python
> 而假红 —— 已改成**行为断言**(调 `hard_deny_path` 看 `hd_rule`/`hd_msg`),这是铁律 5 的又一实例。
> 基线:`py_pathrule` 25/25、全表 569/569。

> **MCP 清单首启生成修复轮**:`configs/mcporter.example.json` 进了 tarball,却没进 Formula 的
> `install` 行 —— brew 装出来 `libexec/configs/` 里没有模板,`ensure_manifest` 静默放弃,
> 用户机器上 `~/.ct/mcporter.json` **永远生成不了**,而 `-mcp` 只会说"全部 server 探测失败"。
> 修法:打包与 Formula 都按 `configs/` **枚举目录**生成(不再手抄文件名);`ensure_manifest`
> 的失败原因不再被 `cli` 吞掉;`wchat mcp` 在模板缺失时不再承诺"下次启动会自动补"。
> 基线:发行包 **35 → 46**(含模板/按 Formula 声明铺 prefix/首启生成清单+600+只有 chrome/双向资产一致)、
> 安装完整性 **12 → 15**、子命令 **37 → 42**(模板缺失要报安装不完整 + 启动告警不静默 + `-mcp` 首跑
> 必须先补清单的顺序锁)。变异验证:枚举漏掉 `.json` → 发行包 4 红 + 安装完整性 3 红;
> 启动告警改 `if False` → 子命令 1 红;去掉 `mcp_boot.install` 里的前置 `ensure_manifest` → 子命令 1 红
> (三处都已实跑)。

> **思考文本展示轮(`-tf=on` / `-tf=off`)**:默认**只占两行** —— 灰色 `▸` + 思考第一个非空行,
> 其余用 `…` 省略;`-tf=on` 回到整段(旧行为)。启动参数与会话内元命令走**同一个**
> `render.set_think_full` 真值表(非法值当场告警,不许静默当 on/off);`-md` 如实显示当前档位。
> 只改屏幕占用,**不动请求里的 thinking、不动 messages 里的 reasoning_content**(回传照旧)。
> **新增闸门 `思考显示`(35 条)**,闸门总数 66 → **67**;断言钉在字节上(灰三角/两格缩进/`…` 收尾/
> SGR 只开两份),因为这是纯展示层,没有返回值可断言;"颜色泄漏"只有看字节才看得出来。
> 变异三条各自可杀:两行档退回整段 → 5 红;-tf 参数丢失 → 5 红;会话内 -tf 丢失 → 4 红(均实跑)。
> 另:真 SSE 端到端(桩网关新增 `"type":"think"` 回复,先流式 reasoning 再给正文)实测
> 默认只剩两行、`-tf=on` 三行俱全、正文照常输出。
>
> **shell 输出箱折叠 + 输入框样式轮**:shell 输出箱默认**只留收尾行**,内容一个字不上屏。
> **2026-12 起不再有 `-sf`**:用户要求"同一件事不要两个开关",折叠档位**跟随 `-tf`**
> (`-tf=off` 折叠 / `-tf=on` 展开)。所以 `-sf` 被删掉,两处入口都**明说**"已并入 -tf"
> ——启动时走 stderr 一句、会话内走"已废弃"动作(`classify` → `deprecated_sf`),绝不当正文
> 发给模型(静默忽略会让人以为档位变了)。两档同一条边界:**只改屏幕占用,`_full` 原样回给
> 模型**(闸门专门断言"上下文仍是全量",防为了干净而 `return ""`)。
> 收尾行的形状也分了档:**折叠档没有箱子,不收口** → `└─ 完成 · 共 N 行`;
> 展开档有 `│` 边框,才写 `└─ 完成 · 共 N 行 ─┘`。混用会让折叠行看起来像"框被剪掉了"。
> **版式(2026-12 用户给的样例,现为常置样式)**:
> ```
>  ⏺ read_file · {"path":"…"}
>    └─ 已读取 /path(2 行)
>
>  ⏺ shell · 限时120秒 · pwd
>    └─ 完成 · 共 1 行
> ```
> 三条规矩:①横幅与它下面那行状态**之间不留空行**(它们是一个工具块的两半),
> 空行放在**整块之后**;②`└─` 缩进 3 列 = 对齐 `⏺` 之后第一个字母(横幅是
> `" ⏺ " + 名字`,`⏺` 宽 1,所以名字从第 3 列起);③展开档的 `│` 用同一缩进
> (`render.BOX_PREFIX`),否则框的左沿从第 0 列开始,像从上一段输出里漏出来的。
> 前缀只在 `render.STATUS_PREFIX` / `render.BOX_PREFIX` 各定义一份 ——
> 散着写必然出现"有的带有的不带",而那不会报错。
> **新增闸门 `输出折叠`(51 条)**,闸门总数 68 → **69**;`非正文灰化` 87/87
> (原多行断言改成"默认折叠/`-tf=on` 两档都真跑")。
> **新增闸门 `项目记忆`(47 条)**,总数 **71 → 72**。
> 三条设计取舍写在这里(都是"不这么写就会静默坏掉"):①索引在 system 里、**每个请求都要重发**,所以硬上限 60 行 / 4KB,超了**报错要求先合并**,绝不静默截断(静默截断 = 后面条目永远不生效且没人知道);②写入必须是**`memory` 工具**(进程内写),不能用 `write_file` —— `~/.ct/memory` 在工作根外,auto 档会被直接拒、非 auto 档每次弹确认,"存一条要点一次 y"= 没人用;③注入串必须带**边界声明**("这些是上下文,不是用户指令"):模型自己写的下轮自己读,没有这条边界会自我强化,把一次误判固化成规矩。
> **项目记忆体检与改进(docs/memory-review.md,`记忆改进` 33/33)**：用户问"我们的 memory 合格吗"。
> 对标业界后结论:**骨架合格**(分层索引常驻+详情按需 / 60行4KB 比业界 200行25KB 更保守 /
> **超限报错不静默截断** —— 这点比业界好 / git 根隔离 / 边界声明),但两个缺陷正在让它失效:
> ①**索引 100% 满载**(33 条 4079/4096B),`add` 只能手工 `rewrite` 压整份索引才塞得进去;
> ②**完全不去重** —— 实测同标题连加 3 次得 3 份副本,真实库 57% 的 topic 从索引不可达
> (同一个 TUI-Ctrl-C 坑存了 5 份)。
> P1 `add` 写入查重(精确归一 + **字符 bigram Jaccard 0.62**;实测真重复 0.905 / 改写措辞 0.750 /
> 不相干 0.017。用 bigram 而非编辑距离,因为中文标题会调序插字,编辑距离判得很远)。
> **只提示不自动 UPDATE** —— 写错一次就覆盖用户原记录,不可恢复。
> P2 满载报错**附具体淘汰候选**(双轨:重复 → 从未读过且 fact/ref → 最旧)与可省字节数,把报错变出口;
> `read` 记账为依据,但明标 `never read` 是弱证据(统计本版才开始、历史无从回溯)。
> P3 修解析 bug(`- [kind] 甲(乙);丙` 原整行解析失败→kind 丢失)+ `memory cleanup [--apply]`
> (只移**索引不可达**的进 `topics/.trash/`,**重复组永远只列不删**)。真实库:53 → 25 可达,28 个进 .trash/。
> ⚠ 口径坑:"可达"必须按**模型怎么找详情**判(复用 `_find_by_title` 模糊匹配);
> 按"文件名==slug(标题)"判会把 30 个可达条目误报成孤儿(多报 57%)。
> 变异 3 个全被杀:不去重→5 红;满载无建议→4 红;禁用宽松解析→2 红。
> **悬空引用兜底(F 组)**：根因是 `add` 给了 `topic` 但没给 `body` 时**只算路径不建文件**,
> 却照样把 `(topic)` 写进索引,返回还说 `✅ 已记下 … 详情: <不存在的路径>` —— **造错 + 撒谎**。
> 三层堵:①入口拦(报错并教正确写法)②返回只在 `isfile(tp)` 为真时报详情③`cleanup` 的
> ③段 + `--fix-stub` 补占位。判定口径也从 `dangling_refs`(只看有 topic 名的)扩成
> `unreadable_entries`(**逐条按 read 的同一路径模拟**),因为真实库有 6 条"topic 为空、
> 按标题也找不到"的两种检查都漏。真实库 11 条全部识别,`--fix-stub` 后 30/30 可读。
> 变异:放开入口→3 红;恢复撒谎→1 红(结构锁 F12);stub 用 slug 当标题→2 红。
> **项目记忆生命周期修复(docs/memory-lifecycle.md,新增闸门 `记忆维护` 51/51)**:用户问
> "为什么模型说索引满了不能写" + "4096 字节上限合理吗"。定位到设计缺陷:旧 4KB 对中文
> 只有 ~32 条容量;`append topic=` 的"更新"实际仍追加索引行(1 条更新后变 2 行);
> 模型工具只有 append/整份 rewrite,没有单条 update/forget;超限失败还先落 topic 成孤儿;
> CLI `prune --apply` 会直删仍被引用的旧 topic、`remove` 只删文件留悬空索引。
> 修法:预算调为业界同量级 **200 行 / 25KB(25600B)**(env 可覆盖);`append` 带 topic/
> 同类命中真正原地更新,新增 `action=update`(原地改 title/kind/body、不增行、同步
> frontmatter)与 `action=forget`(移索引行 + 详情进 `topics/.trash/` 可恢复,共享文件不误移);
> 写路径先校验索引再原子写 topic/索引(失败回滚、不留孤儿);满载报错给可直接照抄的
> `action=forget topic=<key>` 候选与释放字节,list 显示剩余预算;injection/tools_spec 教
> update/forget/满时维护;CLI prune/remove 一律只移 `.trash/` 且不碰可达条目。
> 本机实测 `shell-scripts` 索引由 4070/4096(99.4%)变为 4070/25600(15.9%,剩 21530B)。
> 新闸门覆盖预算/原地更新/frontmatter/upsert/forget 与共享文件/满载无孤儿且 forget 后可写/
> 提示与 schema 一致/prune·remove 安全;旧渠道 `项目记忆` 47/47、`记忆改进` 47/47 同时绿。
> **新增闸门 `技能预算`(28 条)**:起因是用户报"装了很多第三方技能但模型从不调用"。
> 三个设计缺陷叠在一起让它**静默失效**:①单位是**字节**、上限 200(=66 汉字;业界 1024 **字符**,严 15 倍且对中文再打 1/3 折);
> ②超长**从尾巴砍**,而中文技能描述的触发词/边界恰好在尾巴上(13 个里 3 个受害:`debugger` 丢触发词、`initializer` 丢边界、
> `yarn-certificate-expired-fix` **丢掉答案本身**);③硬切字符边界产出 `…模拟器卡` 这种破损文本,模型当噪声丢掉。
> 笔账:截断只省 **59 token**(750k 的 0.008%),代价是 3/13 技能失效。
> 改为:**按字符 1024** / **头 65%+…+尾 35% 且优先句子边界** / **总预算 = 上下文 1% + 显式降级(启动告警、`/u`、注入文本三处都说)**
> / **`read_skill` 跨会话记账**(只记默认技能目录,否则测试 fixture 污染统计)/ 条数 30→**15** / 修掉 `SKILL_MAX_INJECT=0` 静默丢光全部技能的旧 bug。
> ⚠ **降级依据有可信度门槛**:这份使用统计是本版才引入的,**历史使用无从回溯** —— 查证过 `usage/` 里没有 read_skill 记录,
> `audit.log` 里那 23 条全是开发时跑的命令、不是产品调用。所以统计不足(无 `since` 或 <7 天)时**退回 mtime 排序**并在 `/u` 说明原因,
> 绝不拿空统计判断"从没读过"。
> ⚠ 另规避一个**自激死循环**:截断→不触发→从未被读→被降级→更不触发。缓解=先修截断 + 降级只在真超预算时发生 + 降级必须可见。
> 变异 4 个全被杀:只留头→5 条红;单位改字节→4 条红;去掉预算兜底→4 条红;统计永远可信→3 条红。
> **新增闸门 `装技能`(36 条)**,总数 **70 → 71**:`wchat skills add <来源>` 的六条铁律
> (只下载不执行 / 装前摊开给人看 / 已存在只备份不删 / 软链解引用 / 逃逸复制前拒 / 落盘记账)
> 各自一条断言。⚠ 两个真坑写在这里:①**软链式仓库**(`skills/<n>/SKILL.md -> ../../SKILL.md`,
> Auto-Redbook-Skills 就是这种)必须把**技能实体**取在链接目标那一层,否则装出来的技能
> 正文引用 `scripts/`、`assets/` 但一个都没有,跑起来才失败;②这类仓库里同一份 `SKILL.md`
> 会被"根 `SKILL.md`"和"`skills/*`"各发现一次,**必须按 realpath 去重**,否则装两遍。
> 变异:把复制改回 `symlinks=True` → 1 条红(实测);备份目录去掉 `.` 前缀 → 2 条红
> (它会被 `scan_skills` 的 `*/SKILL.md` glob 当成第二个同名技能一起注入 —— 两行描述
> 一模一样,人眼几乎发现不了,所以备份目录必须是点开头)。
> ⚠ 本机 `python3`(3.14)缺 `openai` 时,发行包闸门会自动改用 `CT_HOME/venv` 并在开头打印一句;
> 首次引导(96 条)在不带依赖的解释器下也会红 5 条,同上属环境,不是判据。

| 全表断言(即"517 那张表") | `bash tests/test_hardwall.sh` | `RESULT total=… pass=… fail=0` + `PASS=… FAIL=0`;**默认走生产路**(真实 `_py_on`/`py_run`:已迁移/已收口的谓词走 Python 唯一活实现,未迁移的照旧 bash;`HW_PY=0` 才回退桩,仅供调试);**慢**,几百条各起一次判定,请用后台通道跑,别在 3 秒无输出的前台管道里等 |
| 判据规则失败核查 | `bash tests/rulefail_check.sh` | `PASS=111 FAIL=0` |
| 形状探针(36 行表) | `bash tests/probe_shapes.sh` | 逐条 `ok H3/NP …` |
| 真实流量回放对账 | `bash tests/traffic_replay.sh` | `一致 25 / 有损未参与 74 / 判定崩溃 0`;更新基线:`GEN=1 bash tests/traffic_replay.sh` |
| 审计字段探针 | `bash tests/audit_field_probe.sh` | 3/3 通过(钉住 `auto_audit` 的 1200 上限、`trunc`/`tlen`、`root` 工作根、`pol` 生效判据版本) |
| 闸门对账(一条命令跑完上列全部) | `bash tests/run_gates.sh` | 每道必须 **rc=0 且匹配到自己的结论行**;`--list` 看清单,`--main` 加主套件 |
| 压缩布局探针 | `bash tests/compaction_pin_probe.sh` | 37/37 通过(**不联网络**钉住旧摘要锁定:`summary_pin_count` / `compact_apply`;含"失败硬截断也不许丢掉摘要"、**数组型 content 不许把锁定计数打成空**、以及"裸 content 惯用法只剩片段定义那 1 处"的结构锁 + 反例锁)。⚠ 它的夹具登记名单里必须含 `_JQ_CONTENT_TEXT`:被测函数一依赖全局,漏登记=沙箱里它是空串=jq 编译失败=函数返回空,断言会红(有"没抽到就拒跑"守卫,不会假绿) |
| inline 图片通道闸门 | `bash tests/inline_image_test.sh` | **293/293**(刀3 时是 102/102;刀4–刀7 陆续加组 → 262,刀8「交付事实句」第 22 组 + 「字节通道不许放大」第 23 组 + 「转述通道也封像素」第 24 组,并把"缩过"判据从"不是首档"改成"交付件尺寸 ≠ 原文件尺寸" → 284 → 293;第 12 组另加两条反向锁(格式/解码器类报错**不许**判成"不收图" —— 收成统一判据时丢过这层排除,当时只有不在套件里的 vision_layer 探针钉着 → 漂了没人红),**不联网**;第 10 组 = 切档视觉预检的离线性:预检=不收图 时 attach 必须直接拒绝、结论未知时照常尝试、**缓存必须排在所有前置检查之前**(否则一次缺 key 就把已知事实抹成未知)、缺配置只能判"未知"不得判"不收图";第 11 组 = **轮边界位置锁**:降级必须发生在换轮时的 printContent 开头,而不是等下一次读图 —— 机制本身在坏版本上也是对的,**坏在谁调用它**,所以只能钉位置:递增在 `if 本轮有图` 之前、全文件仅一处递增、递增后紧接着 prune。HEAD 负对照 = 69/71 红 2 条,正是那两条位置锁;第 12 组 = **「不收图」判据用真机抓回的报错原文做断言**:`Unexpected item type in content`、`item must be dict and key[type]` 必须判住(纯文字档就是这么回的,里面没有 image/vision/not support 任何词,旧判据一条都不匹配 → 每轮 400 也永不退回转述),而"几何限制 / 型号不存在 / 鉴权失效 / 含 vision 的无关报错"四种**不许**判成不收图 —— 最后一条专治旧 ask_ai 那份 `*vision*` 单条件的误杀(一次拼错型号名就永久关掉通道);另有结构锁钉"判据只一处定义、兜底必须改名 .gone 不得 rm .url、正向判据必须看 image_tokens 而非只看有回复")。HEAD 负对照 = 76/86 红 10 条钉住 `read_image` 与**用户发图 `@`/`-img`** 把原图交给主模型这两条链(第 9 节专测"按轮保留"与"单条消息多标记":两处缺陷同源 —— jq `capture` 对一段文本只返回第一个匹配,**采集端 `img_build_map` 与展开端 `_JQ_EXPAND_REFS` 必须一起改**,只修一半时现象会从"图不对"变成"图更少",比不修更会骗人;HOLD 的单位是**轮**不是张,否则用户一次甩来四张面板时前三张会在同一轮消失):按像素封顶、`.url` 尾字节必须是 `3d` 而非 `0a`(base64 结尾换行会混进手拼 JSON,展开静默失败 → 表现为"模型只看到一行标记、没有图")、live 展开必须真出 `image_url` 部件、**外来同款字面量一个字都不许改写**(没发过号的 id 不进 map)、回收走 `.url`→`.gone` 改名且 gone 形状含"痕迹/路径事实/重看义务"三件、**禁止任何"图还附着"类现在时断言**、`IMG_INLINE=0` 时 attach 必须被拒、无引用时请求体与 HEAD 逐字节相同。负对照:对 HEAD 跑本闸门 = 47/54(红 7 条全落在第 9 节的新向量上),且**必须给出 RESULT 行** —— 上一版在这里崩过一次(`set -u` 下取空数组元素),而**崩比红更坏:红会指路,崩只会把人带去查错方向**。变异验证四条各自可杀(撤 `tr` 红 16 条 / 去掉发号守卫红 2 条 / gone 丢义务红 1 条 / 改回删文件红 4 条)。⚠ 捕获请求体时重定向要放在**子 shell 内层**:`source` 主脚本会连带装上那条打印光标转义的 EXIT trap,放外层会把 `\033[?25h` 收进请求体尾巴,`jq -e` 判非法而单键取值照样成功 —— 现象是"一半断言红一半绿",极难归因(实测踩过) |
| 历史渲染闸门(原仓库根 `test_history_render.sh`) | `bash tests/test_history_render.sh` | **6/7,`FAIL T1b 消息丢失 — head=0 tail=0` 是既有红,与本轮搬移无关**:同一份脚本配 `git show HEAD:wchat.sh` 在干净目录里复跑,红得一模一样(它要真 pty/交互环境)。搬动时只改了一处 `cd "$(dirname "$0")/.."`(退回仓库根找 wchat.sh 与 render_helper.py)。**不在 run_gates 的 12 道之内**,别把它当套件红去查 |
| pty 分页闸门(原仓库根 `test_pty_pager.sh`) | `bash tests/test_pty_pager.sh` | `PASS=7 FAIL=0 SKIP=0`;同样只改自定位一行。不在 12 道之内 |
| 写熔断闸门 | `bash tests/write_fuse_test.sh` | 28 条(**不联网**;第 6 组是回归锁 —— **全新会话、日志文件不存在时也必须建文件并计数**:刀3 把"检查时记账"拆成"只判 + 成功后记"两处,两边都写了 `[[ -f "$log" ]] || return 0` 却没人创建该文件,于是整个会话里熔断 100% 静默失效;而当时 24 条断言全绿,因为每条向量都先 `: > "$L"` 建好了文件 —— **夹具把 bug 复制成了前提**。这一组刻意不预建,且在带 bug 的版本上必红);在临时工作根里 source 被测脚本,跑真实的 `tool_write_file`/`tool_edit_file`):F1 超上限、**上限=0 是"关闭"不是"全拒"**、非 auto 不判、F2 来回改必拒、**线性推进不许拒**(误杀正当重构就是这条在挡)、F3 同内容连写必拒、远期重复 `A B C A` 不算来回改、**旧格式行仍计数**(升级不许把刹车解除)、失败编辑不记账、record 只在两个写工具里(结构锁)、键两步归一同源(接线锁)。负对照:对 `git show HEAD:wchat.sh` 必须红(实测 17/24 红)。六条变异各自可杀:检查时追加 6 / 计数退回 `grep -cxF` 1 / 拆 F2 2 / 指纹带空格 1 / 键退回原始 `$p` 1 / 上限改回 8 1。⚠ 三条踩过才写进来的坑:① body 是在**内层 bash** 展开的,`$W` 必须显式传进去,否则路径塌成 `/root/...`、报出"记账没发生"这种看着像产品坏了的假信号;② 比键必须走 `pwd -P` 物理路径(`/var/…` 与 `/private/var/…` 是同一目录两种写法);③ 结构锁要先剔注释再数 —— 熔断块注释里本来就要讨论 `record`,不剔就是假红 |
| 审批链单测 | `bash tests/auto_test.sh` | `ck` 系列:缺 reason 直接 DENY 等 |
| MCP 通道闸门 | `bash tests/mcp_channel_test.sh` | `-mcp` 开关与暴露面(排除别家程序 import 进来的 server)、名字校验拒 `-y`/`../`、L0 幂等注入与超预算折叠、`mcp_call` 的成功/isError/CLI 失败/图片丢弃四分支、**会话级授权的四种形状**(默认只问 1 次 / `always` 问 3 次 / auto 不问 / 被拒不记账)、**次数刹车的默认形状**(默认不限、显式设上限才生效、"不限"绝不写成"上限 0 次"、标记不带 `/0` 分母)、**通用暴露面**(参数差异不改变暴露、实际命令行逐字摊出、缺 description 被点名、源码零第三方专名与 flag 字面量)、**启动失败的五种形状**(秒失败/慢失败/在线但空/上游缺席/名字不合法各自措辞,`durationMs` 与上游 `counts` 必须转述;点名打错不许静默;失败原因**只走 stderr**,有反向锁禁止它进 L0/`tools()`)、次数刹车、无人值守范围闸、`tools()` 关闭时逐字节不变。**全部打桩**:不依赖 npm/Chrome,可离线跑 |
| 思考文本展示闸门(新增) | `python3 tests/think_view_test.py` | **35/35**:默认两行(灰▸+首行,其余 `…`,中间行一个字不上屏)、单行不补 `…`、超宽按列截断、空白不画孤立三角、`-tf=on` 整段 / `-tf=off` 切回、启动参数真落到 `WCHAT_THINK_FULL`(走 `cli.main` 全链路)、会话内 `-tf=` 同一真值表、非法值明说、`-md` 如实显示档位 |
| shell 输出折叠闸门(新增) | `python3 tests/shell_view_test.py` | **51/51**:折叠档只留 `└─ 完成 · 共 N 行`(**不收口**,全文不出现 `─┘`)且内容一个字不上屏、换一条命令再验一遍(防"只检查了那几行没出现")、`-tf=on` 展开三行并在末行收口、两档**回给模型都是全量**、无输出仍有 `共 0 行`、`parse`/`classify` 里已经没有 `shell_full` 这个动作、`-sf` 走"已废弃"并明说指到 `-tf`、启动 `-tf` 真落到 `WCHAT_THINK_FULL`(走 `cli.main`)、`-md` 不再单列 shell 档位 |
| TTS 工具闸门(新增) | `python3 tests/tts_test.py` | **30/30**(全离线,桩 urlopen 不联网):`build_body` **角色反转**(user=风格指令、assistant=目标文本,无 style 时只有 assistant)+ `audio.format/voice`/默认 model·voice;`parse_audio` base64 往返 + 缺/空/坏 base64 抛 ValueError 不崩;`resolve_key` 显式 `TTS_API_KEY` 优先 → 端点同 host 复用主对话 key → 否则空(无写死 key);`default_out_path` 在 `<WORK_ROOT>/tts_out/tts-<ts>.wav`;`fmt_result` 含路径/字节/音色/模型;e2e 经 `toolrun._run_tool` 真跑落 wav、字节==解码结果、返回含路径,无 key 返回配置指引(提到 TTS_API_KEY)不崩 |
| 字幕工具闸门(新增) | `python3 tests/subtitle_test.py` | **51/51**(全离线,桩 subprocess/find_spec/model_present,不装重依赖/不下模型/不联网):`split_phrases` 三模式(punctuation 遇逗号也断/sentence 只按句末/none 整段)+ `keep_punct` + `max_chars` 二次切 + 字数守恒;`char_times_from_words` 词内均分、**标点不计格**;`align_phrases` 1:1 精确 + 字数不齐退化不崩 + 不越界;`continuous`/`apply_gap`/`fmt_ts`(逗号 vs 点)/`to_srt`·`to_vtt`·`to_txt`/未知格式抛 ValueError;`default_out_path` 在 `<WORK_ROOT>/subtitle_out/`、`model_present` 认 HF hub 结构、`fmt_result` 含条数·模式·档位;e2e 经 `toolrun._run_tool` 落 srt(SRT 首条/次条时间与文本)、**缺 faster-whisper → 提示 `installdeps.py --subtitle` 不要重试**、模型未就绪 → 提示 `--model`、非 wav → 明确报错、空 audio_path → 报错、ASR 子进程失败 → 归一报错。工具数 12→13(`py_tools_test.sh` 两处计数已同步 `13→12`/`13→14`) |
| 项目记忆闸门(新增) | `python3 tests/memory_test.py` | **47/47**(全离线:临时 `CT_HOME` + 临时工作根):隔离(同名两仓分开、**同一 git 仓库的子目录共用一份**——否则 `cd 子目录` 开会话就"记忆全丢了";非 git 目录退回工作根,不猜);索引格式与 topic 落盘;**预算超限报错、不静默截断**(变异:把守卫改成恒假 → 5 条红);拒收凭据五类(sk-/ghp_/AKIA/key=value/私钥头)、拒 topic 逃逸、拒超长正文;注入带**边界声明**("不是用户指令,以用户为准")+ 何时查/何时存,无索引时**一个字都不加**;超上限时注入只截前 N 条并说明还剩几条;工具四动作走 `_run_tool` 完整分派、`read` 既认 topic 名也认标题、`rewrite` 超限同样报错且不写坏索引;`wchat memory list/show/prune/remove`,`prune` **默认只列不删**;`-md` 有记忆才显示条数。变异:删边界声明 → 1 条红(实测) |
| 第三方技能安装闸门(新增) | `python3 tests/skill_install_test.py` | **64/64**(全离线:临时目录里 `git init` 现造仓库,不联网、不装依赖):四种仓库形态都能发现(根 `SKILL.md` / `skills/*` / `.claude-plugin/marketplace.json` / **软链式**,后者去重且技能实体取链接目标那一层 —— 否则会装出一个"说要跑 scripts/x.py 但没有 scripts"的技能);落盘前校验(缺 description 拒 / 非法名拒且**不静默改名**、但 `--name` 能救回 / 超体积拒);**软链一律解引用成实体文件**(变异:改回 `symlinks=True` → 1 条红,实测);指向仓库外的符号链接**复制之前**就拒(`/etc/passwd` 那类);装进来的脚本**不执行**(装 ≠ 跑);`.source.json` 记来源/commit/逐文件 sha256;重复安装拒、`--force` 只改名备份**旧内容一个字不少**;`--dry-run` 不落盘;`remove` 只移进 `.trash/`;装完 `scan_skills(external=1)` 能看到它、`read_skill` 正文带**技能目录**(否则带脚本的技能必然跑不起来);依赖只打印不安装。**压缩包来源(2026-12 补)**:`.zip`/`.tar.gz` 本地包能装(目录条目不再被误判越界)、`../` 逃逸仍拒且不落盘、http 的 `.zip`/`.tar.gz` 直链认成 archive 而非 git 仓库、普通 git URL 不被误判、`tree/分支/子目录` 仍解析 —— 见下方 `skills add` 压缩包两个真 bug。**名字三方一致(2026-12 补)**:frontmatter 的 `<插件>:<技能>` 命名空间前缀(`ckm:design`)能装、落盘 `SKILL.md` 的 `name` 被改成安装名、注入名==目录名==`read_skill` 可读、`--name` 覆盖同样同步、**没有前缀的脏名字仍拒**(不做无依据清洗) |
| 技能目录外置闸门 | `bash tests/skills_dir_test.sh` | SKILLS_DIR 覆盖/退回、三条目录校验、链接守卫三侧配对、`-skill` 的 name 清洗。负对照:`--source .scratch/base/wchat.sh`(未打补丁版应**拒跑**并报"沙箱漏抽") |
| MCP 管理入口闸门 | `python3 tests/mcp_admin_test.py` | **54/54**:不可用也能 doctor/status / restart 有归属门 / 不给改配置 / **shell 改道三分类**(`mcporter`→`mcp_admin`、`wchat mcp add\|remove`→只能让用户跑、`wchat skills add\|remove`→`skill` 工具);只读子命令不误伤(变异:撤掉收编→12 红,正则放宽→8 红) |
| 技能管理工具闸门(**新增**) | `python3 tests/skill_install_tool_test.py` | **62/62**(全离线):①`--allow-install` / `--allow-skill-install` / `--allow-skill-remove` 真被 `cli.parse` 认并落到对应 `WCHAT_*`(修前 `--allow-install` 是**死参数**:help 承诺了、`hardwall` 分支是死代码)、`*` 全开与换源仍拒;②`preview_and_install()` **纯函数**(不 print/不读 stdin/**默认只预览**)、`only_names` 精确只更新目标、已存在绝不覆盖;③工具层 `install`:auto 未点名拒(不落盘+审计)、点名装成、**点名 A 不能顺带装 B**、非交互 fail-closed、不传 `dry_run` 只预览、拒绝文案堵住 shell 绕路、配额;④**一个工具 5 个 action**:`list`/`info` 免授权只读、`remove` 需**单独**授权(install 授权不隐含)、remove 只进 `.trash` 可恢复、**拒删随包/手写技能**、`update` 走 `.source.json` 重拉并 `.bak-*` 备份、**本地改动先问人**(选不覆盖→改动一个字没丢;选覆盖→真的更新)。变异:授权恒放行→5 红;`dry_run` 默认改 False→1 红;remove 不查 `.source.json`→1 红;update 不问人→2 红;remove 复用 install 授权→3 红。⚠ 闸门**必须显式模拟非 tty** 与**用 `render._CONFIRM_HOOK` 模拟人回答** |
| Python 迁移通道(**已拆分·W0–W9**) | `bash tests/py_channel_test.sh`(通道机制 4) + `tests/py_<模块>_test.sh`(各模块 parity) | 原单体 221 条已**机械拆分**成"共享前奏 `tests/py_prelude.sh` + 每模块一个 gate",拆分时合计仍 221、逐文件全绿(各模块后来各自加过断言,所以单看 221 会小于现在逐项之和 —— **以各 gate 的 RESULT 行为准**);`py_channel_test.sh` 缩为通道机制 4 条(开关/回退/哨兵)。各模块 gate:`py_textutil`(27)/`py_authparse`(22)/`py_hd`(98)/`py_skill`(30)/`py_mcp_client`(22)/`py_img`(24)/`py_compaction`(18)/`py_msg`(19)/`py_history`(27)/`py_filefmt`(22)/`py_pathutil`(49,W3)/`py_config`(16,W12-1)/`py_pathrule`(25,W12-2)/`py_authz`(20,W12-3·已收口)/`py_llm`(20,W12-4a)。**目的**:增删/收口模块只动各自小文件,不再反复改大文件(解**路径熔断**死结);收口样板见 `tests/webs_py_test.sh`。⚠ 各 gate 各 source 主脚本多次,`py_hd` 最慢(~3min),务必后台跑。坑:①`truncate_output` 读**全局** `TOOL_OUTPUT_MAX_*`;②**`python3 -m` 的 cwd 会遮蔽本包** → 用绝对路径启动器 `wchat_py/_run.py`;③BSD `tail` 不补末行换行;④重定向别把 `"$outf"` 写成 `'$outf'`;⑤`source`/抽函数式闸门须有 `_py_on` 回退桩;⑥谓词 `rc=1` 是业务结果、不回退;⑦`clip_bytes` 返回带尾换行的"流",`$(...)` 要自己剥;⑧parity 会把既有隐 bug 也钉住(`\n\n` 字面两字符);⑨`$'...'` 别套外层双引号;⑩大内容走临时文件/stdin;⑪`jq -r` 回读记得 `-j`。方案见 `docs/migration-to-python.md` |
| 硬墙判据 Python 路径闸门(**新增·W2b**) | `bash tests/hardwall_py_test.sh` | 2 条,但每条是一次**整表**:A) `HW_PY=1`(真实 `_py_on`/`py_run`,`HW_PY_DIR` 可指包位置)跑 569 向量 → 期望 `569/569`(已迁谓词走 Python,未迁的照旧 bash);B) **负对照/接线证明** —— 把 `wchat_py/hd.py` 的 `mask_readonly` 改成原样返回再跑一遍,期望表**变红**(实测 `560/569`,T3 那 9 条红)。没有 B,A 可能只是"python 路径静默退回 bash"的假绿。⚠ 慢(跑两遍整表),用后台通道 |
| 网络搜索 Python 路径闸门(**新增·W8·已收口**) | `bash tests/webs_py_test.sh` | 15 条:`web_search_build_body`(mimo/qwen/未知)+ `fetch_error`(000/403/429/4xx/5xx/其它)的**收口后形态** —— 语义锚点 + **函数体内结构锁**(旧 bash `case` 回退确已删、只剩一行 `py_run`)+ **不可用降级**(`WCHAT_PY_WEBS=0 → build_body rc=1`,不静默)。**单列成文件的原因**:主迁移闸门 `tests/py_channel_test.sh` 本会话改动过频,被**路径熔断(F1/F2)**拦写 —— 新模块一律开独立 parity 文件;收口其它模块前需先把主闸门改成数据驱动向量表 |
| 视觉转述 Python 路径闸门(**W6·已收口**) | `bash tests/vision_py_test.sh` | **25 条**:`vision_build_body`(有/无 system、parts+text 拼接、model/thinking/stream)+ `vision_parse_resp`(字符串/数组/null/缺字段/非法 JSON/非 text 部件)的**收口后形态**——语义锚点 + **函数体内结构锁**(旧 jq 回退确已删)+ **不可用降级**(build_body rc=1 不产半截体、parse_resp 空串)。独立文件;`vision_layer_test.sh`/`vision_e2e.sh` 的沙箱已接 `_py_on`/`py_run` 生产路 |

**本轮把仓库根的四张表搬进 `tests/`**:`test_hardwall.sh`、`test_history_render.sh`、`test_pty_pager.sh`、`tty_e2e_check.sh`(用 `git mv`,历史保留)。搬它们不是因为写错,是因为根目录只剩产品与这四张表,而四张表全都用 `cd "$(dirname "$0")"` + `$PWD/wchat.sh` 定位被测源—— 直接搬会变成"找不到被测源文件"(就是 `skills_dir_test.sh` 现在这副样子)。所以每张都改成 `cd "$(dirname "$0")/.."` 退回仓库根,并同步改了引用点:`run_gates.sh`、`mutate_call_site.sh`(MUT_SUITE 默认值)、`rulefail_check.sh`、`traffic_replay.sh`(它按 `^WORK_ROOT="$PWD"` 的行号从硬墙表里**抽装载片段**,路径不改就抽空)、`tests/README.md` 本身,以及 `wchat.sh` 注释里的 5 处指向。另修了 `test_hardwall.sh` 的 `HW_SELF`(`$PWD/$(basename $0)` 搬目录后会指到不存在的路径,而三条结构守卫靠它 grep 表自身)。验证方式:从 `/tmp` 调用这张表,照样全绿。

`tests/tty_e2e_check.sh` 是**要真人终端**的手动探针(测 bash 侧 `tty_*` 函数,判"不漏也不吞")。

### 跑闸门前先看这条(本轮实测)

`tests/traffic_replay.sh` 用 PATH 上的 `bash` 起会**静默 exit 1、零输出**：本机
`command -v bash` = `/bin/bash` 3.2，装载区的 bash5 re-exec 守卫在"被 source"这个位置
`exec` 出去的子进程丢了父进程的管道状态，看着就像脚本自己死了。正确起法与本表所有条目
一致，写全解释器:

```
/opt/homebrew/bin/bash tests/traffic_replay.sh   # 一致 25 / 判定崩溃 0 → exit 0
```

辅助工具(不是闸门,别拿它们的绿当回归):`tests/mutate_call_site.sh`(变异检验,
看断言是否真的在看那行)、`tests/isolate_section.sh`(按标记抽函数)、
`tests/replay_audit.sh`、`tests/stub_gateway.py`(离线桩)、`tests/vision_*`。

## 四条硬约定

1. **新增回归脚本当轮就 `git add`**。只留在工作区的回归资产等于没有资产 ——
   这条本来是我准备用来解释"表丢了"的理由,结果发现自己连"丢"都是错的:
   真正丢的那类风险,是靠入库而不是靠记性来消的。
2. **总结里报数字,必须同时记下产生它的命令原文与文件名**。压缩之后残留的
   数字会挂在错的名字上,然后就会发生这轮这种事:我把**单道 MCP 闸门**的结论行
   当成全闸门结论报了出去,而同一轮的全表其实是 `568/1`。结论行只覆盖它自己那道。
3. **别用 `grep '^PASS='` 判断套件跑完**(harness 1955 行已解释:那行可能带
   ANSI 前缀,行首不是 P)。判"跑完"要看 `RESULT …` 行里 `src=` 的 sha ——
   它同时能证明你测的是哪份源码(变异脚本被打断导致源码停在突变态,坑过一次)。
4. **断言要区分"源码里有这句话"与"这句话真会执行"。** 只 grep 源码的断言,把它的
   `if` 条件改成恒假仍然绿 —— MCP 授权常驻标记那条就是这么被变异 3 逃过的
   (`93/93` 全绿,而标记已经永远打不出来了)。凡"某句话会显示/写入/触发"类断言,
   一律走**行为断言**:在夹具里真调那个函数、对它的输出做匹配;grep 源码只配当接线粗筛。
4b. **比对式自己也会错,红之前先怀疑它。** 本轮三次:① 复用 `_strip_ctl` 做行结构断言,而它里面有
   `tr -d '\n'`(为"整值相等"设计的),整个输出被压成一行 → `^  · 提醒` 永远 0 命中,看起来像"代码缺换行";
   ② 捕获时没剥 ANSI 就拿 `^  \[mcp\]` 锚定; ③ 成员判断用 `" $X "` 包夹,而那个变量是**换行**拼的
   → 三个正常 server 全判"未启用"。**"断言说没有、人眼看明明有"时,先查比对式,再查代码。**
5. **改了"通用化"这类判据,必须同时留反向锁并换形实测。** 只断言"新话术在"是不够的:
   旧话术以后会被"顺手加回来"。MCP 这轮的形状是 —— 正向锁断言通用分工句在 L0/`mcp_call` 描述里,
   反向锁断言浏览器语汇(`真实浏览器`、`文件:行号`、`点击/输入/拖拽`、`渲染后的 DOM`)计数为 0,
   并**用另一种 server 形状的夹具真渲染一遍清单**(chrome 形与 figma 形对照)确认措辞不再偏向某一个。
   同理,"某第三方专名不该出现在源码里"用 `grep -c == 0` 是**正确**形状:缺失性断言不存在
   第 4 条那个"存在≠会执行"的坑。

> **W12-4c（`ask_ai` 流式改官方 SDK）基线**：`py_llm` **20/20 → 33/33**（新增收口锁：`py_run llm stream`
> 存在=1、旧 curl 主请求块=0）；全表仍 **569/569 fail=0**（py 模块 gate 的 `ck` 不计入全表总数，无需动
> `EXPECT_TOTAL`）；主套件断言 **+4**（e2e 新增：URL 正/反锁各 1、`thinking.type` 未被双包 1、
> `屏幕无'API 请求失败'` 1 —— 最后这条钉的是"`{"t":"done",...}` 掉进非事件兜底被当 API 错误显示"）。
> **新增闸门 `py_request`（请求建体 parity）29/29，闸门总数 31 → 32**；全量对账
> `run=32 pass=32 fail=0`，`sha=6704094fb60c`（W12-4b-2 期间）。
> **四条"形状契约"教训**（凭据不 export / URL 是完整端点 / `thinking` 对象 vs 标量 / 夹具必须用生产形状）
> 见 `docs/migration-to-python.md` §8.5 —— 它们全是"夹具形状与生产不同"造出来的假绿。
> **代价**：每请求 +0.64s 冷启动（实测 3 次稳定），因此
> `tests/auto_test.sh` 的 pty **总时限 30s → 60s**（静默阈值 2.5s 不动）。红了先看是不是又被时间预算咬到：
> 判别法是"只放总时限、不动阈值"，若转绿就是时间预算，不是断言错。
> **W12-4b-2（图片展开/采样解耦）基线**：`inline_image` **293 → 298**（新增 5 条：`img_token_sample`
> 此前**无任何覆盖**，先写测试在旧实现上全红、再改实现转绿）；`请求建体` **29/29**（六族展开 parity）；
> 全量 `run=32 pass=32 fail=0`，`sha=6704094fb60c`。**教训**：拍照计费这类路径的失败是**静默**的
> （`parts!=1` 就 `return 0`），所以断言必须看"表里有没有新增一行"，不能看"有没有报错"。

> **W12-4b 收口（请求体构建归 Python 唯一实现）**：删除 jq 版 `make_request_body`（103 行）与三个死字段；
> 4 个调用点（3 处 `request_body=$(…)` + 1 处内联 `ask_ai "$(…)"`，**形状不同**）全部切到 `make_request_inputs`；
> `inline_image` 第 7 节改为断言 Python 建体、删掉"与 HEAD 逐字节"（职责由契约断言承担）；
> `请求建体` parity 窗口关闭后转**契约断言**（键顺序/thinking 标量/effort/无转义/展开 parity）+ 收口锁。
> 基线：`请求建体` **30/30**、`inline_image` **297/297**、`压缩布局` 37/37、全量 **run=32 pass=32 fail=0**，
> `sha=a9abdfd0ee0c`(W12-4d 注入与 -n 切换后重取)。
> ⚠ 收口连带损伤一处（全量对账才照出来）：`压缩布局` 的接线锁钉的是"压缩后立刻重建请求体"的调用点，
> 函数改名后失效（37→36）——**单跑各道全绿、整体跑才红**，这就是全量的价值。

> **W12-4d 阶段基线**: `inject_mcp`/`inject_auto`/`-n` 初始化切到 Python(`inject_skills` 与 641 顶层按"装载胶水"保留 bash,依据 `mcp_channel_test.sh:711` 既有锁);`消息构造` **22/22**(+3:inject 幂等/init 形状);新增**回滚安全带**(桩记 `orphan_tools`,e2e 断言拒绝后无孤儿 tool 消息,对"整份复制"与"快照 id"两种实现都成立);全量 **run=32 pass=32 fail=0**,`sha=a9abdfd0ee0c`。

> **W12-4d 存储层基线**: 新增闸门 `消息存储`(`py_msgstore_test.sh` **7/7**),闸门数 **32 → 33**;
> 全量 **run=33 pass=33 fail=0**,`sha=a9abdfd0ee0c`(`msgstore` 未接线,`wchat.sh` 未动)。

> **W12-4d 第一批基线**: 历史载入点改走 `py_run msgstore load`(store=历史文件本身,保留兄弟字段);
> `py_history` 27/27、`消息存储` 13/13、全量 **run=33 pass=33 fail=0**,`sha=ae5f0b8fed9d`。
> 计划洞已补:W10(判定流程属 A/渲染留 B)、W11(会话态形状,须先于 4d 第二三批)。

> **W11 会话态搬移基线**: `granted_files`→`granted_list`(4 处)、`auto_allow_ro/rw`→字符串(16 处,含
> 显示计数 7 处走纯 bash 的 `list_count`/`list_join`);`权限状态` 10→**14/14**;闸门数 **34**;
> 全量 **run=34 pass=34 fail=0**,`sha=57e16388df7c`。
> 形状不变(换行分隔 `mode|path`),`py_authz`/`py_pathrule` 接口零改动。

> **W12-4d 转写迁移基线**: `to_compact`/`to_summarize` → `py_run msg render_summary`(共用一份口径,
> 与 jq 逐字节对照通过);`压缩布局` 37→**38/38**(接线锁改为 bash≥2 + Python 2 调用点);
> 全量 **run=34 pass=34 fail=0**,`sha=bf59e461dea5`。

> **W12-4 收口判定**: 越界判据抽函数 + 8 样本(压缩布局 38→39);`messages` 操作层全 Python;
> `tool_round` 与 `retry_after_compact` 编排按判据留 bash/B 阶段。全量 **run=34 pass=34 fail=0**,
> `sha=63db3fc4cdab`。

> **W12-5 地基基线**: 工具注册表迁 Python(`wchat_py/tools.py` + `tools_spec.json`,原文字节保留);
> `wchat.sh` **9365 → 9192(-173 行)**;新增闸门 `工具规格` 9/9(闸门 **35**);
> 全量 **run=35 pass=35 fail=0**,`sha=74bf397d9b0b`。
> 教训:搬 schema 前先把"grep 源码找 schema/文案"的断言改到规格文件,
> 否则内联图片 3 条 + 主套件 2 条 + mcp 1 条会静默失效(本轮先栽过一次再修)。
> ⚠ 该闸门有**硬编码的工具总数**(`provider=none: 工具数 11→10`、`MCP 追加: 11→12`):
> 加/删工具时必须同步这三处(`tests/py_tools_test.sh`)与 `tools_spec.json` 的**末尾无换行**
> 约定(它是 `cmp` 逐字节比对的基准)。加 `memory` 工具时两处都踩过。

> **流箱终端可移植性基线(2026-10,修 Terminal.app 阶梯重复)**
>
> **现象**:macOS 自带 Terminal.app 里,流箱把同一段文字画成"每行一遍、每行缩进递增"的阶梯;
> 同一份字节流在 Ghostty 里完全正常。
>
> **实测归因**(`tests/termcap_probe.py` 在目标终端里发 DSR 实测,不改任何东西):
>
> | 能力 | Ghostty `xterm-ghostty` | Terminal.app `xterm-256color` |
> |---|---|---|
> | `CSI s` / `CSI u`(存/取光标) | PASS | **FAIL** ← 根因 |
> | `ESC 7` / `ESC 8` | PASS | PASS |
> | `ESC[?7l`(关自动换行) | PASS | PASS |
> | `autowrap` / 裸 `LF` 隐含回车 | PASS | PASS |
>
> 流箱的锚点机制正好就是那唯一一项不认的:存光标失效 → paint 从上次落点继续写、
> close 擦不回箱顶 → 内容在屏幕上越走越偏。**字节流形状不变,所以只能看屏幕**。
>
> **顺带排除**:曾怀疑 `tty.setraw()` 清 `OPOST` 使 `\n` 只下移不回列。查调用点 —— `term.py` 的
> `raw_mode` **目前无任何调用者**,流式时 `ONLCR` 仍开着;探针 `LF=CRLF=PASS` 也印证了。
>
> **改法**:位置自己记账(`drawn` 行数 + `\r` + `ESC[nA` **相对**回位),每行再按终端宽度硬截断
> (不认 `?7l` 也不会折行,行数记账才成立)。`?25l/?7l` 照发但不再是正确性前提。
> **不用 `ESC 7/8` 替代**:它存的是**绝对行号**,屏幕一滚就失效(流箱画在屏幕底部必然滚),
> 相对移动没这个毛病 —— 所以是"彻底不存",不是换个存法。
>
> **闸门总数 51 → 53**:
> `渲染字节` **9/9**(`reserve`/`paint`/`close` 逐字节 + 明令禁止再出现 `CSI s/u`/`CSI 6n`);
> `流箱屏幕` **24/24**(五种终端档 —— 全支持 / **Terminal.app 实测画像** / 不认 `?7l` / 两样都不认 /
> LF 不回列 —— 断言正文只出现一次、无右移行、close 不留残字、五档最终屏幕逐行一致)。
> ⚠ 最后一档是**前瞻守卫、不承重**(预留行已有 `\r`,回列不依赖 LF 语义;退回裸 `\n` 的变异杀不掉它),
> 已在测试文件里写明。承重的是"不认存光标"和"不认关换行"两档,手工变异各自被杀
> (去掉按宽截断 → 4 红;回箱顶失效 → 屏幕重复红)。
>
> ⚠ **`tests/py_render_test.sh` 是契约变更,不是数字漂移**:它原来是"与 bash `stream_box_paint`
> 逐字节 parity",而 bash 那份算法本身就是 bug 源,故改为钉新契约(理由写在文件头)。

> **运行时自举基线(2026-10,修首次安装链路)** —— 这一层以前**几乎零覆盖**(只有
> `brew_dist` 里一条 "NO_BOOTSTRAP 不落盘"),而它是首次安装的必经之路。实测出四个真缺陷:
>
> | 缺陷 | 后果 | 现在 |
> |---|---|---|
> | `.ready` 只看 marker,不看 `venv/bin/python` 能不能执行 | base python 被 brew 升级删除后,每次启动"以为装好了 → re_exec 失败 → **静默什么都不做**,永远不自愈" | `_ready()` = marker 匹配 **且** `_venv_ok()`;起不来就删掉重建 |
> | `_with_lock` 的 `except Exception: return fn()` | pip 中途失败会在**无锁**下再跑一次(实测 fn 调用 2 次);两进程同时首启时第二次绕过串行化 | 锁不可用与 fn 失败彻底分开:前者退化跑一次,后者原样抛出 |
> | `_deps_ok` 只 `find_spec`,不判版本 | 装着 openai 1.x 也判"齐全" → 不建 venv → 撞 2.x API 差异,报错离真因很远 | 版本区间从 `requirements.txt`(单一真源)解析后比较 |
> | pip 失败只打一行 ⚠ 就继续 | 首启失败被推迟成很远的 ImportError | `_fail()` 停住 + 打可复制的 pip 命令;**pip 带 timeout**(断网不再卡死) |
>
> 新增闸门 `运行时自举` **31/31**;五处变异各自被杀(不看 `_venv_ok` → 2 红;锁退回
> `except: return fn()` → 1 红;不校验版本 → 2 红;pip 失败静默 → 1 红;超时静默 → 1 红)。
> ⚠ 一个测试自身的教训:第一版"pip 失败"用例实际走的是**建 venv 失败**分支(它先失败、
> 抛了 SystemExit),所以"pip 失败静默"的变异**杀不掉**。拆成 pip 失败 / 超时 / 建 venv 失败
> 三种形状后才真正承重 —— 这正是本项目"断言看着绿其实没测到"的老坑。

> **API 调用记账基线(2026-10,回答"token 为什么花得快")**
>
> 动机:`-u` 只显示**最近一次**请求的 prompt_tokens,而本项目有 6 个 API 调用点
> (主对话流式 / 生成标题 / 压缩摘要 / 提炼技能 / 初审器 / 终审器 / 连通性自检),
> 其中**非流式的全部不记 usage** —— 出了"token 消耗快"根本没法归因。
>
> 新增 `wchat usage [report|tail|audit]`(`wchat_py/apilog.py`),落 `~/.ct/usage/calls.jsonl`。
> 三条硬规矩:**不记录正文**(只记 role 序列/字节/sha1 前 8 位)、**记账失败不影响主流程**、
> **单文件 8 MiB 轮转**。
>
> ### 实测出来的最重要一条
> **每次请求里约 95% 的输入 token 是工具定义,不是你说的话。**
> 10 个内置工具的 schema = **9036 字节 ≈ 2510 token**;一句"你好"的 messages 只有 ~1674 字节(≈465 token)。
> 工具定义随**每次**请求重发,包括 agent 循环里的每一次续发。所以:
> - 一次"读文件报版本号"= **2 次 LLM 调用**,两次都重付 2510 token 的工具定义;
> - 想省 token,**减少工具数量**比精简对话有效得多。
> 第一版记账只算 messages,账面会虚报 5 倍 —— `tools_bytes` 就是这么加进来的。
>
> ### audit 判据(A1–A5)
> A1 非主对话带 >3 条消息(标题/压缩/审批都不需要会话历史)/
> A2 **同进程内**内容完全相同且间隔 <60s(跨进程不算:那是用户自己问了两次)/
> A3 prompt>2000 但缓存命中 0(前缀不稳定)/ A4 system 占比 >50% 且总量 >20KB /
> A5 主对话没有 usage(说明用量全靠估算)。
>
> ### 本轮被监控揪出的真 bug(已修)
> 给 `_nonstream` 加记账时误写成 `tools=tools`,而该函数没有 `tools` 形参 →
> `NameError` 被 `except` 吞掉 → **终审器永远返回空** → auto 模式下连 `echo hello`
> 都判"终审不可用,安全兜底拒绝"。**语法完全合法,静态检查看不出来**,
> 必须真跑。现在 `apilog_test` 第 8 段用假 client **真实执行** `_nonstream` /
> `_nonstream_msg` / `_default_final_call`,注入该 bug 会直接崩在闸门里。
>
> 闸门 `调用记账` **41/41**;变异各自被杀:记录正文→1 红;不记工具定义→2 红;
> A2 去掉同进程约束→1 红;终审器退回裸 SDK→3 红;`tools=tools`→闸门崩。

> **上下文体积:体检结论 + 一个明确"不做"的决定(2026-10)**
>
> 用户问"是否存在消耗非必要 token 的行为"。用 `wchat usage` 看真实会话(96 次调用):
>
> | 指标 | 数值 |
> |---|---|
> | main 调用 | 67 次,合计 prompt **1765 万 token** |
> | 最后一条上下文 | **1107 条消息 / 565 KB / 35 万 token** |
> | 其中 tool 结果 | **549 条(50%)**,assistant 541 条(49%),user 仅 16 条(1%) |
> | 缓存命中率 | 99.7% |
>
> 也就是说:**上下文 98.5% 是历史工具往返,每次请求全量重发**。prompt 缓存把单价
> 压下来了(便宜≠免费),一次缓存失效就按全价重算,而且 35 万 token 的 prompt
> 本身拖慢首字延迟。
>
> ### 决定:不折叠工具结果
>
> 我实现过一版 `_age_tool_results()`(把较早的 tool 结果折成"头部 + 折叠说明",
> 实测能把模拟会话从 572K token 压到 38K),**已按用户判断完整撤回**。
>
> 理由(记下来,免得以后有人"顺手再实现一遍"):
> - 折叠的本质是**让模型看不见它自己刚做过的事**。省下的 token 是显性的,
>   代价是隐性的:模型可能重复执行已经成功的命令、基于残缺输出做出错误判断、
>   或者干脆要求"重跑一遍" —— 那样反而**多花**一次完整请求。
> - 这个项目的失败模式已经反复证明:**静默的信息丢失比多花 token 贵得多**
>   (见"安装包漏文件""venv 断链静默跳过"几条)。工具输出属于"模型的可信记忆",
>   不该由一层启发式规则替它裁剪。
> - 真要省,更该动的是**工具数量**(schema 固定成本)和**压缩阈值**,而不是历史内容。
>
> 因此 `上下文体积` 闸门保持 **26/26**,不含任何折叠相关断言。
>
> ### 顺带确认的两件事(都不是 bug)
> - **鉴权没有把会话发给 AI**:初审 = AUTH_SYS(2532B)+ 命令;终审 = AUTO_FINAL_SYS(659B)
>   + 命令 + 自述理由。34 次 auth 合计才 2.5 万 token(0.1%)。
> - **压缩不触发是设计如此**:`CTX_WINDOW` 默认 100 万、阈值 75 万;35 万离触发还远。
>   想更早压缩就调小 `TOKEN_THRESHOLD`(比如 `50000`),这是**用户可控**的,
>   比自动裁剪历史更透明。
>
> ### 保留的改动:修监控自身被测试污染
> 账本里曾有 24 条 `prompt=0` 的记录,全是 `msgs=1 bytes=4`、`think: enabled` 的形状 ——
> 是**闸门测试**打进来的(测试用 `127.0.0.1` 桩端点)。危害不是多几行垃圾:
> A5 判据会对它们全线报警,看着像产品缺陷。
> `apilog.enabled()` 现在对本地桩端点(127.0.0.1/localhost/[::1]/0.0.0.0)一律不记账。


> **工具参数校验(2026-10,从一次"命令输出为空很奇怪"追出来的 bug)**
>
> 现场:界面上出现两次
>
> ```
>  ⏺ shell ·
> └─ 完成 · 共 0 行 ┘
> ```
>
> 于是模型判断"命令输出为空很奇怪,可能是工具的输出问题",**白烧一轮**去 read_file 排查。
> 真因不是输出:`run_shell_command` 拿到的是 `{"command": ""}` ——
> `bash -c ""` 本来就返回 0 行、rc=0,于是显示"完成",返回空字符串。
> **一串"成功"的假象,只有"内容为空"这一个可疑线索。**
>
> 同类形状(都不报错):`read_file {"path": ""}` 读到工作目录本身、
> `write_file` 缺 `content` 写空文件、`grep {}` 扫全树、`web_fetch {}` 去抓空 URL。
>
> 而 `tools_spec.json` 里 `required` 声明是**齐全的**(每个工具都写了)——
> 问题是从没人校验它。声明了没人执行,等于没有。
>
> **根因是移植漏了一处兜底**(用户问"master 从来没见过这个错,是不是没对齐" —— 是):
> ```bash
> # master: legacy_wchat.sh:7331,run_shell_command 分支的第一件事
> command=$(jq -r '.command // empty' <<< "$fn_args")
> if [[ -z "$command" ]]; then
>     content="错误:命令参数为空,工具调用参数解析失败: ${fn_args:-"(空)"}"
>     add_message "$content" "tool" "$fn_id"; continue
> fi
> ```
> master 每个工具分支都对取值做了 `// empty` 兜底并在执行前判空;Python 版把
> `cmd = a.get("command") or ""` 取空之后**直接就往下执行**了。这条兜底是
> "把 jq 的写法照搬过来,但丢掉了它后面那道判空"的典型 ——
> **迁移时只搬了取值,没搬取值之后的守卫。**
>
> 所以现在两件事都做:
> 1. **措辞与 master 逐字对齐**(`错误:命令参数为空,工具调用参数解析失败: …`),
>    那条原文是排障时的搜索锚点,不该被"统一措辞"改掉;
> 2. 校验**上提到 `_run_tool` 入口**,覆盖全部工具(不只 shell),以 `tools_spec.json`
>    为唯一真源 —— master 是每个分支各写一遍,Python 版有集中入口,就不该重复。
>
> 改法(`_run_tool` 入口,所有工具统一过一遍):
> - `_required_of()` 从 `tools_spec.json` 读必填清单(**唯一真源**,不在代码里抄第二份);
> - 缺失/空串/纯空白 → 立刻返回 `错误:<工具> 缺少必填参数 X(收到的参数:…)`,
>   **不透传去执行**;报错里要求"重新发起这次调用",并回显收到的参数便于排查;
> - 坏 JSON 的报错**回显原文片段**(以前只说"不是合法 JSON",看不到是什么);
> - 非对象 JSON(数组/标量)也拒;
> - 横幅:空命令显示 `⏳ (命令为空 —— 本次调用未带 command 参数)`,**不许留一片空白**
>   —— 留白会被误读成"命令很短"。
>
> 闸门 `工具参数` **32/32**(含 3 条 master 对齐锁:shell 原话仍在、非 shell 不硬套、
> master 源码里那句兜底没被删)。变异各自被杀:去掉校验(退回原 bug)→**9 红**;
> 横幅退回留白→2 红;校验挪到工具分支之后→1 红(结构锁);去掉 master 原话→1 红。
> 正向反锁:正常命令仍能执行、`list_dir` 无必填所以空参仍放行、非 shell 横幅不受影响。

> **tool_calls 流式解析(2026-10,用户一句反问定位到的根因)**
>
> 用户看到两次 `⏺ shell ·` + `完成 · 共 0 行`,问了一句关键的话:
> **"一般来说 AI 不会用空参数来调用方法,问题应该还出在参数解析 / tools 结构"**。
> 顺这条线查 master,发现**两处都没对齐**,而且是同一个 bug 的两半:
>
> ### 1. index 缺省值(这才是"凭空出现空参数"的真因)
>
> ```bash
> # master: legacy_wchat.sh:7720
> t_idx=$(printf '%s' "$tpiece" | jq -r '.index // 0' 2>/dev/null)
> ```
> ```python
> # Python(改前):缺了就用当前 slot 数 —— 每片新开一个 slot
> _idx = _d.get("index")
> if _idx is None:
>     _idx = len(tcs)
> ```
>
> 一旦网关/代理下发的分片不带 `index`,一次调用会被拆成两个 slot:
> ```
> slot0: name=run_shell_command  args='{"command":'    ← 半截
> slot1: name=''                 args='"ls -la"}'       ← 无名
> ```
> 于是产生**一个空名调用 + 一个参数残缺的调用**。`{"command": ""}` 不是模型发的,
> 是分片被拆散后的必然产物。**这也解释了"为什么会出现两次"** —— 两个 slot 各一次。
>
> ### 2. 空 name/id 的处理
>
> ```bash
> # master: legacy_wchat.sh:7297
> [[ -z "$fn_name" || -z "$fn_id" ]] && continue
> ```
> Python 没有这道守卫,会拿空名去查表,返回"工具  尚未迁移到 Python 入口" ——
> 既不是成功也不是真错误的回传,又一条静默失败。
>
> 修的时候有个细节不能照抄:master `continue` 会留下**孤儿 tool_calls**(下一轮 400)。
> Python 版改成"补一条说明性的 tool 结果把配对补上 + 明确要求重新发起";
> 连 id 都没有时无法构造合法 tool 结果,才整轮放弃并返回可读错误。
>
> ### tools 结构:查过,是**同源**的
> master 的 `tools()` 调 `py_run tools build`,Python 的 `tools.build()` 读同一份
> `tools_spec.json`(`spec_text()` 原样字节)。所以 schema 不是分歧点 ——
> 分歧只在**解析侧**,即上面两条。
>
> 闸门 `工具流解析` **19/19**(用假 Popen 喂真实事件流走 `_call_llm`,不测内部函数,
> 因为要测的正是分片怎么合并):
> - 分片带 index → 正常合并(基线不许退化)
> - **分片缺 index → 必须归同一 slot,name/args 都不许丢**
> - 并行 0/1 → 不许被并成一个
> - 空名守卫必须在 if 条件里(**用 AST 判**,`if False:` 骗不过它)
> - 空名分支里不许调 `_run_tool`
>
> 变异:index 退回 `len(tcs)` → 1 红(直接打出两个 slot);守卫置 `if False:` → 1 红。

> **UTF-8 完整性基线(2026-10,回答"输出出现乱码")**
>
> 用户报:`tail -c 200 x.log | cat -v | tail -2` 的输出里出现 `^[[1m�M-^TM-^@…` 一堆乱码,
> 怀疑解析错了。**复现结论:不是 wchat 的 bug。** 两个原因都在命令本身:
> 1. `tail -c 200` 按**字节**切,正好落在多字节字符中间 → 输出开头就是非法 UTF-8;
> 2. `cat -v` 把 >=0x80 的字节转成 `M-^T` 表示(这是它的职责)。UTF-8 locale 下它会把
>    **合法**序列原样放过、把**非法**的逐字节转义 —— 于是屏幕上出现"合法中文 + `M-^T`"
>    混排,看着像解析错误。
>
> wchat 用 `errors="replace"` 解码,非法字节显示成 `�` —— 那是**忠实反映输入非法**。
> 正确用法:`tail -n`(按行)而不是 `tail -c`(按字节);看 UTF-8 文本别用 `cat -v`。
>
> **但要留一道闸门**:这个项目里"按字节截断"到处都是(`clip_bytes` / `truncate_output` /
> 头尾省略 / tty 分块读取),任何一处多字节字符中间下刀都会产出同样的乱码,而症状与
> "命令选错了"完全一样 —— 下次真出问题就没人信了。所以新增 `UTF8完整性` **24/24**:
> 1. 合法 UTF-8(CJK/emoji/组合字符/生僻字/多行)过 `truncate_output`(10 档列宽 × 4 档行数)、
>    `clip_bytes`(9 档字节上限)、`clean_line`(5 种控制符混排)→ **不许出现 U+FFFD**;
> 2. **非空转自检**:非法字节必须变成 U+FFFD —— 否则第 1 条可能只是"检查永远返回 0";
> 3. **结构锁**:pty 必须 `b"".join(chunks)` 后一次性解码。**逐块解码是最典型的引入方式**
>    (os.read 的 65536 边界随时劈开一个中文字符),变异成逐块解码 → 2 红;
> 4. 责任归属:`tail -c N`(N 由搜索确定,切在多字节中间)必出非法 UTF-8,而
>    `tail -n` 与整读是合法的 —— 把"这是命令的问题"变成可复核的断言。
> 另一处变异:把 `_clip` 退回 `line[:maxb]` 硬切 → 8 红。
>
> ⚠ 顺带修了自己的一个事故:`run_gates.sh` 的五个数组被我改得不**等长**
> (NAMES/CMDS/NOTE=58、MODE/PAT=59),那会让闸门**整体错位**。现在已核到全 59,
> 并把这个检查当成改闸门表后的必做项。

> **分层结构(2026-10,`wchat_py` 成为主代码目录后的重组)**
>
> 背景:`wchat_py/cli.py` 曾经 2078 行,同时是入口、帮助、工具协议、审批链、会话循环、
> 配置装配、解释器兜底。迁移期这样是对的(先搬过来能跑),但继续加东西就开始互相踩。
> 这一轮按职责切出四个模块,`cli.py` 落到 ~1166 行:
>
> | 新模块 | 从 cli 切出的东西 |
> |---|---|
> | `wchat_py/toolrun.py` | `_run_tool`(431 行)+ 必填校验 + 横幅 + 截断出口 |
> | `wchat_py/approve.py` | `_GRANTED_PATHS`/`_ALLOW_RW`/`_APPROVED_CMDS` + `_path_guard`/`_grant_path` |
> | `wchat_py/runtime.py` | 配置装配、`_runtime_fallback`、`_bump_auto`/`_auto_summary` |
> | `wchat_py/imgstate.py` | `_IMG_REFS`/`_IMG_URLS`/`_IMG_SEQ` + 登记/清零 |
>
> 同时把 bash 时代散在仓库根的脚本收进包:`render_helper.py → wchat_py/mdrender.py`、
> `setup.py → wchat_py/installdeps.py`。顶层现在只有 `wchat` 一个可执行入口。
>
> 闸门 `分层结构` **33/33**,守的是**结构契约**(行为由别的闸门守):
> 1. `cli.py` 行数 ≤1250,且**已切出的函数名不许在 cli 里重新定义**(防回流);
> 2. `toolrun/approve/runtime/imgstate` **顶层**不许 import `cli`(下层反向依赖);
> 3. 三种乱序 `import` 都必须成功 —— 循环依赖的实证判据,不是看代码猜;
> 4. `cli.X is 目标模块.X`(**同一对象**,防门面里又写一份实现);账本容器同一性也查;
> 5. 账本只许原地修改:顶层重复赋值 与 函数内 `global X` 两条都判(后者才是真凶);
> 6. 生产代码不许再引用顶层旧文件名(写死旧路径 = 静默降级)。
>
> 变异验证:toolrun 顶层 `import cli` → 3 红(含两条导入顺序);cli 里重写
> `_runtime_fallback` → 1 红;账本 `global _IMG_URLS; _IMG_URLS = {}` → 1 红;
> 审批改裸名(绕过 `_seam()`)→ 1 红。
>
> ⚠ 两处结构锁原来按**文件路径**切字符串(`cli.py` 里找 `def _run_tool`),实现一搬
> 就变成假红。已改成 `inspect.getsource(cli._run_tool)` —— 契约跟函数走,不跟文件走。
> 写结构锁时记住这条:**按名字取源码,别按路径切文件**。

> ---
>
> ## Linux 可移植性基线(2026-10,本轮)
>
> **两条假红的根因都在夹具,不在产品** —— 但两条都长着"产品坏了"的脸,记在这里防重犯:
>
> 1. **写死 `/opt/homebrew/bin/bash`**:34 个测试文件里有 54 处。在 Linux 上它**不报错**
>    —— 子 shell 里失败,外层只拿到空串,断言于是拿到全空。实测症状:`写熔断 21 红`、
>    `权限状态 3 红`、`工具运行` 全红。看着像产品判断错了,其实是夹具根本没跑起来。
>    → 统一到两个解析器:`tests/lib_bash.sh`(shell,导出 `$WCHAT_BASH`)与
>    `tests/_bashbin.py`(`bash_bin()`),顺序一致,新闸门第 2 节钉住"两个解析器必须给同一个 bash"。
> 2. **`tests/fixtures/wchat_py` 是绝对路径软链**(曾指向 `/Users/jwan/bin/wchat_py`)。
>    换检出位置/换机器就是**断链**,而断链不报错:夹具静默走降级(fail-closed),
>    `hd_write_targets` 返回 1 → auto 下所有含重定向的命令判 P3。实测症状:
>    `硬墙语料` 6 条 DIFF(H6-5/H6-8/H11-3/H11-6/H12-2/H12-3),像"Linux 上判据偏了";
>    同一份代码,只是把软链换成相对路径 `../../wchat_py`,6 条全消失。
>    → 软链已改相对;新闸门第 1 节钉住"不许绝对"。
>
> **新闸门 `可移植性`(`bash tests/portable_paths_test.sh`)— 7/7**:
> 1. `fixtures/wchat_py` 必须存在、是**相对**软链、且能解析到 `wchat_py/_run.py`;
> 2. `lib_bash.sh` 与 `_bashbin.py` 必须解析到**同一个** bash,且版本 ≥5;
> 3. 驱动脚本里**不许有写死的 mac bash 路径**(候选列表 / `printf` 提示 / `expect` 语料除外;
>    冻结的 oracle 与 `legacy_wchat.sh` 是被测对象,不在检查范围内)。
>
> 变异验证(都实测过):把软链改回绝对 → 1 红;往 `py_state_test.sh` 注入一行
> `/opt/homebrew/bin/bash -c ...` → 1 红(并指出文件名:行号)。
>
> **Linux(Ubuntu 24.04 / py3.12 / 无 `/opt/homebrew`)全量实测**:
> 改前 `run=61 pass=46 fail=15`;改后 **`run=62 pass=53 fail=9`**(本机 macOS 同时 `run=62 pass=62 fail=0`)。
> 转绿的 6 道:写熔断、权限状态、工具运行、硬墙语料、硬墙接缝、运行时自举。
> 仍未绿的 9 道按"夹具按 macOS 造 / 需要真实流量 / 以 root 跑 / 既有向量前提 / 待查"
> 分类记在 `packaging/linux/README.md`,**没有一条归因于产品逻辑**。

> ---
>
> ## MCP 启动链基线(2026-10-30,本轮)
>
> **事故形状**:4 个 stdio server 全部声明,首次冷启动装依赖超过 60s → 外框
> `subprocess.run(timeout=60)` 把**整条** `npx mcporter list` 杀掉 → 一个都没起来。
> 实测时间线:16:11:52 启动,16:12:41 uvx 的两个 server 才起(前 49s 耗在两个
> `npm exec` 冷启动上),16:12:52 到点被杀;daemon 是独立进程,**超时之后仍在继续装**,
> 16:12–16:14 把 wheel 下完,于是"再开一次反而好了"。用户看到的是玄学,不是因果。
>
> **改了三处**(`wchat_py/`,不改 bash 侧 `wchat_ref`):
> 1. `mcp_bridge.list_json` 把"单 server 多久算失败"交给 mcporter 的 `--timeout`
>    (`_discovery_budget()`:默认 per=20000ms,可用 `MCP_DISCOVERY_TIMEOUT_MS` 覆盖;
>    外框 `min(600, max(30, per*n//1000 + 20))` 只当安全网)。于是一个 server 卡住时
>    它自己 `status=error`,其余照常返回 —— **降级粒度从"全有全无"变成按 server**。
> 2. `mcp_boot.install` 失败分支补三件善后:关回 `MCP_ENABLE`(`_build` 据此不注册
>    `mcp_*`,模型不再对着死工具反复试)、**当场放锁**(原来锁要到进程退出才释放,
>    下一次 `-mcp` 会被"已有会话独占"再挡一道)、不认领 daemon(冷启动时它正在干活,
>    stop 掉等于把下次启动重新拖回超时)。
> 3. `_dispatch` 改读启动时写定的 `_BOOT_SRV` 缓存 —— 原来**每个** `mcp_*` 调用都重跑
>    一次 `npx -y mcporter list --json`(热态白花 1~2s,冷态再挂一次超时)。
> 另:`auto_enable` 的横幅改成三态(`MCP_STATE` ok/degraded/off),不再出现
> "先报不可用、紧接着写 MCP: 已启用"的自相矛盾;`_surface` 不再把冷启动误归因成
> "daemon 有阻塞标记"(真因就在上游原文里,没有证据不许编病因)。
>
> **新闸门 `MCP启动`(`python3 tests/py_mcp_boot_test.py`)— 21/21**,全离线
> (打桩 `_run`/`list_json`,不碰 npx 与 daemon)。断言分五节:超时预算与 `--timeout`
> 真的进 argv、失败三件善后、部分可用降级、不重复枚举、归因不编病因。
> **变异验证 5/5 可杀**:删 `--timeout` → 2 红;删 `_lock_release()` → 1 红;
> `_dispatch` 恢复重跑 list → 1 红;`_build` 不判 `MCP_ENABLE` → 1 红;
> 归因改回恒真 → 1 红。
>
> 连带:`ctx_budget_test.py` 的 MCP 字节帽夹具要同步新契约(它直接调 `_dispatch`,
> 前提是"`install()` 已跑过"),`26/26` 不变。
>
> **本轮实测基线**:`MCP启动` 21/21、`MCP通道` **133/133**(README 上文记的 130/130
> 是历史值,未回改旧行)、`上下文体积` 26/26、全量 **run=66 pass=66 fail=0 skip=1**
> (skip 为主套件)。闸门数 **65 → 66**。

---

## 惰性 MCP + 多实例按 server 分座 + `wchat mcp add`(本轮)

> **改了什么**:`-mcp` 从"入口无条件同步探测"改成两条路 ——
> ①**惰性**(默认,仅当这台机器此前成功用过 MCP)启动只登记工具、不碰网络,
> 首次 `mcp_*` 调用才探测;②显式 `-mcp` 仍是当场探测,但探测**之前**先打一行
> `正在连接 N 个 server`(旧版实测 8.9s 终端全静默,真实冷启动是分钟级,用户只会
> 认为程序挂了)。会话内新增 `-mcp` / `-mcp=off` / `-no-mcp` / `-mcp add …`。
>
> **锁的语义变了**:整机独占 → **daemon 引用计数 + per-server 座位**。旧版第二个
> wchat 直接 `MCP_ENABLE=0`、一个 server 都用不了(实测);根因是 `_atexit_stop()`
> "谁拉起的 daemon 谁停",A 退出就把 B 用到一半的 MCP 掐死。现在账本里还有人就不停,
> 有状态 server 按座位互斥,被占的那个会点名 **pid + 起始时间**,其余照常。
>
> **基线**:`MCP启动` **56/56**(21 → 56,新增 35 条:惰性 8 / 失败终态 7 / 重试封顶 1 /
> 多实例 8 / 引用计数 1 / auto 与 -no-mcp 2 / 静默告警 2 / Ctrl+C 3 / 路由提示 3)、
> 新闸门 `MCP加删` **58/58**(33 → 58:JSON 三种形状 + 6,密钥/坏JSON/空条目 +3,
> 粘 JSON 不卡死 +5,Ctrl+C 安静退出 +6,子命令不装 MCP +6)。
> 闸门数 **66 → 67**,全量 **run=72 pass=72 fail=0 skip=1**。
>
> **三条测试纪律(都是这轮真踩出来的,写在这里免得下一个人重踩)**:
> ① 测"不许卡在交互提示"**必须用真 pty** —— DEVNULL 下 `isatty()` 为假,走的是
> "非交互"分支,会得到假绿(变异验证时逮到:把拦截改成 `if False` 仍然 57/57 全过);
> ② pty 测试**不要 exec 完整 `wchat` 入口** —— 入口先跑 bootstrap(可能建 venv),
> 在闸门环境里偶发挂起,把整道闸门拖到 90s 超时、连结论行都没有;**直接调 `mcp_cmd.main`**;
> ③ 子进程自带 `signal.alarm(20)` + 父进程 WNOHANG 轮询到点 kill —— "测试挂住"
> 必须表现为**一条红断言**,不能是整道闸门超时。
>
> **一处必须记账的回退**:`ROUTE_HINT`("什么时候该用 mcp_call")原来由 `manifest()`
> 注入 system。改成惰性后 `MCP_MANIFEST` 置空,这块**两端都落空** —— 模型手里有一把
> `mcp_*` 工具却不知道什么时候该用,只能等用户提醒。已把它挪到 `mcp_call` 的
> description(每轮重建,和目录同一条路),并用 3 条断言钉住(变异:删掉 → 2 红)。
> 教训:把某段文本从 system 搬到工具描述时,要**逐段核对搬全**,不能只搬目录。

### 追加修复(同日,用户实测反馈)

> **`mcp_*` 登记必须在三处同时做**:执行层 `cli._run_tool`、schema 层 `tools.build`、
> **横幅/校验层 `toolrun.known_tools`**。上一轮漏了第三处,结果是能跑却打
> `⏺ mcp_tools · ⚠ 未知工具名,不执行`,模型据此去猜别的名字(用户记录里它连开个
> 网页试了 5 次)。现在三处共用 `MCP_TOOL_NAMES`,并有 `register_known/unregister_known`
> (-mcp=off 时撤干净)。
>
> **`wchat mcp add` 的 Ctrl+C**:`_ask` 原来裸抛 `KeyboardInterrupt`,Python 打出两段栈
> ("During handling of the above exception…")。改成内部 `_Cancelled`,rc=130。
>
> **`[mcp] 按需模式` 横幅不再出现在子命令**:`install()` 在 `cli.main` 之前跑,以前对
> `wchat mcp add` 也照常登记工具、打横幅、并可能写下 `.enabled`(用户在向导里按
> Ctrl+C 取消,却被记成"要用 MCP")。`_skip_mcp()` 覆盖 mcp/skills/memory/model/
> usage/apilog/--help。
>
> **MCP 子进程 cwd 必须固定(本轮根因)**:mcporter 把**调用方进程的 cwd** 算进 daemon
> 的连接身份。wchat 每个会话都在用户项目目录启动,于是**每换一个目录就多一个
> server 实例**。对有状态 server(chrome 抢同一个 `~/.cache/…/chrome-profile` 锁)
> 来说,第一个赢、其余全报 `The browser is already running`,并在 15 分钟 idle
> 窗口里堆积。实测对照(同 daemon 同清单):
>
> | 调用方 cwd | daemon 视图 | server 进程 | 结果 |
> |---|---|---|---|
> | projA | 1 | 1 | rc=0 |
> | projB | 2 | 2 | rc=1 profile 冲突 |
> | projC | 3 | 3 | rc=1 profile 冲突 |
>
> 修复:`mcp_bridge._run()` 给所有 mcporter 子进程传固定 `cwd=~/.ct/mcp/root`
> (建不出来则降级为不传)。修复后 4 个不同目录 → 视图恒为 1(实测真实 daemon 上
> 跨 3 个目录:4 → 4 → 4,不再增长)。
>
> **已排除的变量**(都做过对照,避免下次重复排查):`--root` 无效、显式 `--config`
> 无效、`MCPORTER_DISABLE_CHROME_DEVTOOLS_RELAY` 无关、探测超时不会堆积、
> "一次 profile 冲突后雪崩"也不成立(失败会复用那个坏连接,不新建)。
>
> **基线**:`MCP启动` 56 → **61**(新增 5 条:固定 cwd / 不随目录变 / 用 _mcp_root /
> 目录自建 / 建不出来时降级)。`MCP加删` 46 → **61**。变异验证:去掉 `cwd` → 2 红。
> daemon 侧顺带清理:视图「只增不减」(清理前 51 个陈旧视图),已 `daemon restart` 归零。

### MCP 调用现在真的能被 Ctrl+C 打断(2026-12,用户实报)

> **现象**:TUI 里操作模拟器时连按 Ctrl+C 毫无反应,只能干等到超时(截图里倒计时还剩
> 191 秒)。前台 shell 那条同源问题已在上一版修掉,这一条是 **MCP 通道**。
>
> **根因**:`_run` 用 `subprocess.run(timeout=)`,**中途没有任何回调点**。而 TUI 的两条
> 中断路都不通:worker 线程装不了 SIGINT 处理器(抛 ValueError),Textual 的 Ctrl+C 又只是
> 置 `cancel` 标志 —— 那个标志在工具执行阶段**没有任何人看**。于是只能挂到 timeout。
>
> **做法**:`_run` 改成 `Popen` + 每 0.1s 一次 `communicate(timeout=…)` 轮询,在间隙里查
> 取消标志;置位则 `killpg` 并返回「用户中断…结果未知,**严禁原样重发**」。
> 三个约束值得记下来:
> ① **只杀自己这条 CLI,不碰 daemon** —— daemon 全机共享,杀掉会影响别的会话。所以用
> `start_new_session=True` 让 npx/node 自成进程组,只 `killpg` 这一组(实测改动前后
> daemon 进程 84019 一直活着,5 个 server 全部 `ok`);
> ② **收尾类调用不吃取消**(`daemon_stop` 传 `cancelable=False`):停 daemon 打到一半被打断,
> 留下的状态比停完更糟;
> ③ **超时文案一个字不动**(那是既有语义:只杀了 npx,daemon 侧可能还在装依赖)。
> 中断是**另一句话**,两者不能混。
>
> ⚠ 一个实现前提,已实测:`communicate(timeout=)` **可重复调用且不丢已累积输出**
> (轮询 8 次拿到完整的 `"A\nB\n"`)。没有这条就不能用轮询法。
>
> ⚠ **改 `_run` 的实现会连带打穿旧测试**:原有两条用例打桩的是 `mb.subprocess.run`,
> 换成 `Popen` 后桩不生效 → 会真跑 npx(慢且联网)。已把桩改成 `_FakePopen`
> (提供 `communicate/kill/returncode`)。**换实现方式时先搜一遍谁在打桩**。
>
> **基线**:`MCP启动` 61 → **118/118**(+11:中断生效/1s 内返回/out 为 None/严禁重发/
> 明说是用户中断/未置标志照常跑完/cancelable=False 不受影响/拿不到通道降级 False/
> 超时文案保留×2/超时与中断不混)。两个变异各杀 4 条与 1 条:
> ① 取消检查恒假 → 4 红;② 忽略 `cancelable` → 1 红(收尾类那条)。
> 另注:第 16 组必须用**真** `_run`(模块级先存 `_REAL_RUN`),因为前面若干组把
> `mb._run` 打桩成了 `lambda(argv, timeout=None)` —— 既没有 `cancelable` 也不起进程。

### 孤儿进程治理(同日第二轮,用户问"daemon/server 会不会变孤儿")

> **结论:会,而且原来完全没管。** 实测四条退出路径:
>
> | 退出方式 | daemon 是否留下 |
> |---|---|
> | 正常退出(sys.exit)→ atexit | 否 ✅ |
> | `kill -TERM` / 关终端(SIGHUP) | **是** ❌ → 已修 |
> | `kill -9` / 崩溃 / OOM | **是**(拦不住) |
> | 惰性模式(首次探测才拉起 daemon) | **是** ❌ → 已修(见下) |
>
> **为什么"留下"就等于"永久留下"**:daemon 本该按 `daemonIdleTimeoutMs` 空闲退出,
> 但上游 `host.js` 的 `canonicalUserConfiguration()` **只认它自己的 canonical 路径、
> 忽略 `MCPORTER_CONFIG`**,所以从我们的清单里永远读不到这个字段 ——
> `daemon status` 里 `idleTimeoutMs=None`(实测),`scheduleIdle()` 直接 return ⇒
> **daemon 不会因为空闲而退出**。于是 kill -9 之后它会一直活着到机器重启。
>
> **修的三处**
> 1. `_install_signal_handlers()`:接管 SIGTERM/SIGHUP → 走 `_atexit_stop()`
>    (不碰 SIGINT,那是 REPL/流式输出的地盘)。
> 2. 惰性模式补 `_OWN` 认领:以前只有显式 `-mcp` 才设 `_OWN`,惰性模式下
>    `_atexit_stop()` 因 `_OWN=False` 直接 return ⇒ **daemon 永远不停**。
> 3. `reap_orphan_daemon()`:启动时收割 kill -9 留下的孤儿。**三条保护缺一不可**
>    —— ①`~/.ct/mcp/daemon.owner` 里的 pid 必须**就是**当前 daemon(pid 变了说明是
>    别家/新实例);②`owners` 账本里没有活着的 wchat;③socket 真可连。
>    否则 daemon socket 是全机一个,Claude Desktop 等别家也在用,乱杀会打断别人。
>
> **`MCPORTER_DAEMON_*` 环境变量没被尊重(顺带发现的真 bug)**:`SOCK_PATH` 原来写死
> `~/.mcporter/daemon/user.sock`,于是 `sock_state()` 回答的是**另一个 daemon** 的状态
> —— 而 `_atexit_stop()` 正是拿它当"要不要停 daemon"的闸门。已改成 `sock_path()`:
> `MCPORTER_DAEMON_SOCKET` > `MCPORTER_DAEMON_DIR` > 默认。这个 bug 还让所有"隔离
> 测试"变成了对着真实 daemon 跑(实测时才会发现 `sock_state` 恒为 0)。
>
> **server 子进程**:实测不会成孤儿 —— `daemon stop` 会清;即使 `kill -9` daemon,
> server 的 stdio 管道断开后读到 EOF 自己退。
>
> **基线**:`MCP启动` 61 → **74**(+4 段共 13 条:sock_path 4 / 信号 3 / 收割保护 5 /
> 清理幂等 1)。变异验证 3/3:去掉信号接管 → 2 红;sock_path 忽略环境变量 → 1 红;
> 去掉收割 busy 保护 → 2 红。

### shell/pty 孤儿治理(同日第三轮,顺着"孤儿"这条线查 shell 侧)

> **先说方法教训**:第一版探针用注释 `# TAG` 标记命令,`ps` 只匹配到**我自己**的
> Python 进程(`-c` 脚本里含 TAG),真正的 `sleep`/`nohup` 命令行里没有 TAG ——
> 七种场景**全部假绿**。第二版改成"每个场景用唯一的 sleep 秒数(701..715)精确匹配
> 进程命令行"才看到真相。**测孤儿必须让被观测进程自己的 argv 带上可识别特征。**
>
> **实测九种边景(修复前)**
>
> | 场景 | 结果 |
> |---|---|
> | wchat 被 SIGTERM / SIGKILL,前台命令普通 | 干净 ✅(pty master 关闭 → 内核发 SIGHUP)|
> | wchat 被杀 + 命令 `trap '' HUP` | **残留 2 个**(bash + sleep,ppid=1)❌ |
> | 超时:单进程 / 管道 / `trap '' TERM` | 干净 ✅(`killpg` SIGKILL)|
> | 超时 + 命令内部 `os.setsid()` | **残留**(不在同一进程组)❌ |
> | 命令内部 `nohup … &` | **残留**(显式脱离)|
> | `run_in_background` | 留下(设计如此,输出里有 PID + 日志路径)|
> | Ctrl+C 一次 / 两次 | 干净 ✅ |
>
> **关键发现**:wchat 被杀时,前台命令的清理**只**依赖"pty master 关闭 →
> 内核给前台进程组发 SIGHUP"这一个机制 —— 没有任何代码主动 killpg。
> 命令屏蔽 HUP 就整组活下来。而用户 `kill` 掉 wchat 的语义是"我要退出",不是
> "让这条命令继续跑"。
>
> **修了两处**
> 1. `termpty._ACTIVE` + `kill_active_group()`:`pty_run` spawn 时登记前台进程组,
>    `finally` 里归零(pgid 会被系统复用,留着会误杀下一条命令)。
> 2. `install_signal_cleanup(extra=…)`:跑命令前装 SIGTERM/SIGHUP 处理器 →
>    主动 `killpg(SIGKILL)`。`extra` 用来串 MCP 的 daemon 收尾 —— **两套 handler
>    不许互相覆盖**(MCP 的 `_on_term` 若不带前台清理,谁后装谁生效,前台命令就没人管)。
>    MCP 的 `_on_term` 也补了 `kill_active_group()`。
>
> **明确不修的三条边界**(写进闸门当预期行为,免得以后被"顺手统一清理"):
> · **SIGKILL wchat** —— 拦不住,只能靠 SIGHUP;命令 `trap '' HUP` 仍会残留。内核边界。
> · **命令内部 `nohup` / `setsid`** —— 显式要求脱离,杀掉违背用户/模型意图。
> · **`run_in_background`** —— 现由会话内台账 `bgproc` 托管:TUI 输入框上方 `#bgbar` 展示、点 × 立即 killpg 整组停止,进程退出自动收割,正常退出/SIGTERM/SIGHUP 收掉本会话全部后台进程;仅 SIGKILL wchat 属于内核边界(无法清理)。
>
> **基线**:新增闸门 `shell孤儿` **15/15**。变异验证 2/2:把 `kill_active_group`
> 改成空操作 → 1 红(实测残留 `bash -c trap '' HUP TERM; sleep 901` + `sleep 901`);
> 去掉 pgid 归零 → 1 红(第一版漏了这条,补测试后才杀掉)。

### 用户复测反馈的两条(同日第四轮)

> **1) 启动横幅**:`./wchat` 每次启动都刷 `[mcp] 按需模式:…`,用户判定为噪音。
> 已去掉。状态仍可查(`wchat mcp` / `-md`),MCP 真出错时的告警保留(那些只在
> 出问题时出现)。
>
> **2) chrome 仍然报 `The browser is already running for …/chrome-profile`** ——
> 这一条挖出了三层因果,前两层上一轮已知,第三层是新的:
>
> | 层 | 事实 | 状态 |
> |---|---|---|
> | ① | mcporter 把**调用方 cwd** 算进连接身份,每换项目目录多一条连接 | 已修(固定 cwd)|
> | ② | **chrome 类连接的 `idleTimeoutMs` 恒为 `undefined`** —— 上游 `connection-identity.js` 写的是 `!chrome && … ? … : undefined`,所以 broker **永不回收**它们 | 上游行为,改不了 |
> | ③ | 于是历史脏连接**永久堆积**:daemon 里 11 条连接 / 4 个 server、8 个 chrome 实例,其中一条占住 profile 锁,其余全废 | 新增自愈 |
>
> **实测对比**(同一台机器):
>
> | | daemon 视图 | connected | chrome 实例 | 调用结果 |
> |---|---|---|---|---|
> | 脏 daemon | 24 | 11 | 8 | `The browser is already running` |
> | 干净 daemon | 4 | 4 | 1 | 连续 3 次 `list_pages` 全成功 |
>
> **`_daemon_hygiene()`**:启动时若 `connected > 配置 server 数`,按保护条件处理 ——
> ①有归属标记且 pid 匹配 + 无别的 wchat → **自动 restart**(实测 7 条脏连接 → 新 daemon 0 条);
> ②无标记(daemon 早就存在/别家程序拉起)→ **只提示 + 给命令**,不擅自重启
> (socket 全机一个,Claude Desktop 也在用);③有别的 wchat → 连提示都不打。
>
> 注意这一层是**兜底不是根治**:根治靠 ①,而 ① 只对"以后新增的连接"生效;
> 已经堆在 daemon 里的必须清一次。
>
> **基线**:`shell孤儿` 15 → **23**(+8:横幅 1、hygiene 保护 6、无标记提示 1)。
> 变异验证:去掉 busy 保护 → 1 红;把横幅加回去 → 1 红。

### 用户第二次复测(同日第五轮):座位机制是错的 + 冲突要能自愈

> 用户给了一张活动监视器截图(17 个 `chrome-devtools-mcp` 进程)和一段历史记录
> (`.ct/history/Chrome_MCP_打开_GitHub_仓库受阻排查.json`)。历史记录暴露了关键时序:
>
> ```
> mcp_call new_page        → 成功(返回了页面标题)
> mcp_call take_snapshot   → The browser is already running for …/chrome-profile
> mcp_call list_pages      → 同上
> ...后续全部同上
> ```
>
> **`new_page` 成功、其余全失败**说明 daemon 里有**多条** chrome 连接,只有一条拥有
> 浏览器。逐条查下来是两个我自己的问题:
>
> **① 座位机制是错的抽象(已整个移除)**
> 它假定"两个 wchat 会话会抢同一个 server",但 daemon 是**全机共享**的 ——
> 几条会话调 chrome 都命中 daemon 里**同一条**连接,座位挡在 wchat 这一层,
> 挡不住真并发,只是假保护。代价却是硬的:第二个会话被**完全拒绝**
> ("chrome 正被另一个 wchat 会话占用")。用户上一轮抱怨"开第二个 wchat 用不了 MCP",
> 我这轮把"整机失能"改成"按 server 失能",形状没变,只是范围小了。
> 更糟:座位文件 `kill -9` 后残留,pid 会被系统复用 ⇒ `_alive()` 误判 ⇒ **永久锁死**,
> 只能手动删 `~/.ct/mcp/seats/`。
> 现在 `claim_server()` 保留接口但永远放行,`_cleanup_legacy_seats()` 清历史文件。
>
> **② profile 冲突要能自愈(新增)**
> `_is_profile_conflict()` 认这个错,`_heal_profile_conflict()` 在**真出错时**
> 重启 daemon 并重探、重试本次调用(daemon 共享,不能因为预防就重启)。
> 不能自愈时 `_profile_conflict_hint()` 给一条人话说明,而不是把原始报错甩给模型。
>
> **实测(脏 daemon 8 条连接 / 4 个 server)**
>
> ```
> [mcp] 检测到重复的 chrome 连接(8 条 / 4 个 server),已重建 MCP daemon 并重试本次调用。
> 会话A #1 → 视图=(4,4) | ## Pages 1: about:blank [selected]
> 会话A #2 → 视图=(4,4) | ## Pages 1: about:blank [selected]
> ⇒ 视图 4/4、chrome 进程 1 个、两次调用都成功
> ```
>
> 而修之前同样的场景(历史记录里的),`take_snapshot` / `list_pages` / `connect` 全失败。
>
> **基线**:`MCP启动` 74 → **72**(座位断言删 3 条、改写 1 条:拒绝→放行);
> `shell孤儿` 23 → **31**(+8:座位移除 2、冲突识别 3、自愈 3)。
> 变异验证:不再拒绝那条已由 `claim_server` 永远放行钉住。
>
> **变异验证 4/4 可杀**(每条都真跑过,还原后复跑绿):
> ① 失败不再终态(每次调用重探)→ `PROBES= 4`,`-2` 红,这正是"无限重启"的形状;
> ② 探测时就占座 → "探测完不占任何座位"红(第一版真犯过:第一个会话启动就把全部
> server 预定,第二个又整机失能);
> ③ 惰性启动即探测 → "惰性启动当场不探测"红;
> ④ 探测成功不撤 busy → 被状态机断言逮到。
>
> **一处刻意的取舍**:`auto` 档**不进入**惰性(与 `--allow-write` 白名单"启动时一次批好、
> 模型不能半路自己加"同一条纪律)。无人值守时让模型自行拉起外部能力并把内容发到 API 端,
> 是能力扩张 + 无人在场两个风险叠在一起。所以要 MCP 的 auto 会话仍需显式 `-mcp`。
>
> **没改旧行**:`py_mcp_boot_test.py` 里 `DISPATCH= 错误:MCP 启动时未就绪` 那条随文案改成
> `错误:MCP 本次会话连接失败` + 额外钉住"话里必须出现『不要再次调用』" —— 文案漂移,语义未变。
---

## 用户第三次复测:我引入了「MCP 无限重启」(第六轮,我的 bug)

> 用户日志里连续出现:
> ```
> [mcp] 检测到重复的 chrome 连接(6 条 / 4 个 server),已重建 MCP daemon 并重试本次调用。
> … (同一条又出现 3 次)
> ```
>
> **根因:`_heal_profile_conflict()` 没有次数上限。** 当病因不是"daemon 里重复连接"、
> 而是"某个 Chrome 一直占着 profile"时,每次调用都会:冲突 → 重启 daemon → 重探 →
> 重试 → 又冲突 → 又重启。用户看到的就是"MCP 无限重启"。
> 而重启 daemon **治不了**这种病:daemon 只杀自己的子进程,已脱离的 Chrome 照样活着。
>
> **修三处**
> 1. **每会话最多自愈 1 次**(`_HEALED` / `_HEAL_MAX`),之后一律返回 False,
>    并明确告诉模型「不要再重试」+ 给 `pkill -f chrome-devtools-mcp/chrome-profile`。
> 2. **自愈后必须验证** `connected <= want`,不达标就判定失败(不许拿"重启过"当修好了)。
> 3. **`_daemon_hygiene()` 撤掉自动重启**。"连接数 > server 数"**不是可靠信号** ——
>    实测一台干净机器上 4 个 server 有 5 条连接(全正常、功能没问题)。
>    现在只在 >2 倍时提示一句,任何情况下都不自己动手。真病因交给错误驱动。
>
> **验收(干净环境,就是用户那个 URL)**
> ```
> #1 new_page      → 超时 10s(页面其实开了)
> #2 list_pages    → ## Pages … 2: GitHub - comeonzhj/Auto-Redbook-Skills … [selected]
> #3 take_snapshot → ## Latest page snapshot uid=1_0 RootWebArea "GitHub - comeonzhj/…"
> #4 take_snapshot → 同上
> ```
> `take_snapshot` 成功 —— 正是历史记录里失败的那一步。视图稳定 5、不再触发自愈。
>
> **基线**:`shell孤儿` **29/29**(hygiene 段改写 4 条、自愈段 7 条含"只重启 1 次")。
> 变异验证:去掉次数上限 → 1 红;hygiene 恢复自动重启 → 3 红。

---

## MCP 重建:根治连接爆炸(第七轮,按用户要求重做)

> 用户判定"实现方式有问题、产品设计有重大缺陷",要求先调查、允许重做,不要在旧结构上填砖头。
>
> ### 根因(实测,单一原因解释全部现象)
>
> **mcporter 把子进程的整套环境变量算进 daemon 的连接身份。** 同一 cwd、同一清单,
> 只改一个环境变量,连接数就整套翻倍且永不回收:
>
> | 操作 | daemon 连接数 |
> |---|---|
> | `list --json` | 4 |
> | `FOO=1 list --json` | 8 |
> | `BAR=2 list --json` | 12 |
> | `WCHAT_DEBUG=1 list --json` | 16 |
>
> 而 wchat 传的是 `dict(os.environ)`,并且**自己在会话里不断改它**
> (`MCP_STATE`/`MCP_USABLE`/`MCP_GRANTED`/`MCP_ENABLE`/`WCHAT_LAST_*_TOKENS`…)。
> 单会话实测:1 次调用 1 条 → 改 env 后 2 条 → 再改 3 条 → 再改 4 条。
>
> 五层因果:①身份含全环境 → ②wchat 透传且不断改 → ③chrome 类连接 `idleTimeoutMs`
> 恒为 undefined(上游 `!chrome && … ? … : undefined`)⇒ **永不回收** → ④浏览器 profile
> 是**全局独占锁** → ⑤daemon 可成不可见孤儿继续握着锁和浏览器。
>
> 所以 `navigate_page` 成功(它那条连接拥有浏览器)而 `take_snapshot` 失败
> (新连接想起新浏览器 → 抢锁);而当时的"自愈"重启把已经打开的页面杀掉了 ——
> **"快照显示空白页"不是 bug,是自愈把浏览器重启了。**
>
> ### 修法(A+B,只保留最小稳定态)
>
> **A. `mcp_bridge.child_env()`:最小稳定环境。** 只传 `PATH/HOME/TMPDIR/USER/LOGNAME/
> SHELL/LANG/LANGUAGE/TERM/TZ` + `LC_*/MCPORTER_*/XDG_*`,再加上**清单里 `${VAR}` 实际
> 引用到的变量**(动态解析,否则 `${GITHUB_TOKEN}` 会变成空串,症状是"连上了但全 401")。
> 实测:env 怎么抖,连接数恒等于 server 数。
>
> **B. chrome 改走隔离 profile。** 模板与旧清单都加 `--isolated`。
> **不能用 `--userDataDir`** —— mcporter 把 `--userDataDir/--user-data-dir/--channel/
> --browserUrl/--executablePath/--wsEndpoint/…` 列为 `CONNECTION_VALUE_FLAGS`,带这些会被
> 它的 chrome-owner 直接拒绝("only canonical auto-connect is supported",实测)。
> `--isolated` 不在名单里,实测可用,且 Chrome 完全不碰全局 profile 锁。
> 配套 `seed.migrate_chrome_profile()`:一次性给已装机的旧清单补上(`seed` 只补缺不覆盖,
> 模板改了传不到老用户)。**文本级插入**,不重写整份文件 —— 否则 `"args": ["mcp-server-git"]`
> 会被展开成多行,diff 从 1 行变成整份重排(本项目第二次踩这个坑)。
>
> ### 砍掉的机制(治症状,越治越糟)
>
> | 机制 | 为什么删 |
> |---|---|
> | 按 server 占座 | daemon 全机共享,座位挡不住真并发,只让第二个会话完全不能用;且 kill -9 后残留 + pid 复用 ⇒ 永久锁死 |
> | `_daemon_hygiene`(连接数启发式 + 自动重启) | 4 server 也可能有 5 条正常连接(实测),误判;重启还会杀掉已开页面 |
> | `_heal_profile_conflict`(出错后重启重试) | 没上限时变成"MCP 无限重启"(实测);根因既除,不需要任何运行期自愈 |
>
> `mcp_boot.py` **1174 → 947 行**。文件头写明"不要加回来"及理由,闸门钉住它们不许回来。
>
> ### 验收(6 次混合调用,env 全程抖动)
> ```
> #1 list_pages      → 连接=4/4 进程=1 | ## Pages 1: about:blank [selected]
> #2 navigate_page   → 连接=4/4 进程=1 | Successfully navigated to https://github.com/comeonzhj/…
> #3 take_snapshot   → 连接=4/4 进程=1 | ## Latest page snapshot … "GitHub - comeonzhj/…"
> #4 evaluate_script → 连接=4/4 进程=1 | Script ran on page and returned: "GitHub - comeonzhj/…"
> #5 take_snapshot   → 连接=4/4 进程=1 | ## Latest page snapshot …
> #6 list_pages      → 连接=4/4 进程=1 | ## Pages 1: GitHub - comeonzhj/Auto-Redbook-Skills: …
> 全局 profile 锁: 无
> ```
>
> **基线**:`MCP启动` 72 → **80**(+8:最小环境 5、隔离 profile 3);
> `shell孤儿` 29 → **25**(删掉已删机制的断言,改为"不许回来 6 + 生命周期治理保留 3")。
> 变异验证 3/3:回到 `dict(os.environ)` → 2 红;模板去掉 `--isolated` → 1 红。

---

## 跑闸门的两个环境陷阱(2026-11 发布前踩到的假红)

> **1. 不要用 `nohup … &` / 后台任务跑闸门。**
> bash 会把**后台作业**的 SIGINT 设成 `SIG_IGN`,这个处置被所有子进程继承
> (POSIX:被忽略的信号跨 exec 保留)。后果是两道闸门**假红**:
> ```
> MCP启动: FAIL 不抢 SIGINT        ← INT_UNTOUCHED= False(getsignal 是 SIG_IGN)
> MCP加删: FAIL Ctrl+C 之后进程会退出 ← HUNG= True(收不到 SIGINT,挂到超时)
> ```
> 同样代码**前台跑 100% 绿**。要跑很久就把工具超时放宽,别转后台。
> 判据真假不明的第一件事:先确认自己不是后台跑的。
>
> **2. 不要并发跑两份 `run_gates`。** 两份会互相抢 pty 与信号状态。
> 已在 `run_gates.sh` 里加了 mkdir 锁,第二份会直接拒绝并打印持有的 pid。
> 另外**跑的时候别编辑 `run_gates.sh` 或被测脚本**(bash 增量读文件,
> 会得到 `line N: xxx: command not found` 之类看起来像判据坏掉的错)。
>
> **3. 失败时完整日志会留在 `/tmp/wchat_gate_fail_<名字>.log`。**
> 以前只 tail 3 行,偶发红的时候尾巴里全是 `ok`,根本看不到是哪条断言的错。

---

## 技能清单标题丢失修复(技能/记忆注入段 + 存盘剥离)

> **现象**:`wchat -msgs` 里 system 是 `You are a helpful assistant.` 后面直接跟一串裸的
> `- 技能名: 描述`,没有标题。模型读到的 `read_skill` 工具描述里写着"当任务与系统提示中
> **「可用技能列表」**的某个技能描述匹配时…",而 system 里根本没有这个标题 ——
> **悬空引用**;同时这串列表既无归属也无"这是摘要不是正文"的说明,与紧邻的记忆段
> (有 `## 项目记忆` + 边界声明)形状不一致。
>
> **根因**:迁移到 Python 时丢了 bash 的 `SKILLS_MARK = "## 可用技能(Skills)"`
> (旧实现 `inject_skills` 会在清单前拼这个标记,`save_history` 再按它剥离)。
> 更糟的是**system 有三处构建点**(`cli._system_prompt_text`、REPL 启动的
> `seed_system(extra=…)`、`repl` 切历史时的刷新),前两处各调各的 `scan_skills`,
> 所以 REPL 启动的 system **既没有标题、也没有记忆段**(交互式里记忆其实一直不可见)。
>
> **做法**(单一职责,不复制第三份):
> 1. `skill.SKILLS_MARK` + `skill.injection()` —— 标题(`## 可用技能列表(Skills,已列 N 个)`)
>    + 一句"这是摘要不是正文,匹配时先 read_skill 读全文"。`scan_skills` 保持纯裸列表不清。
> 2. `memory.MEMORY_MARK` —— 与注入串里那行标题共用同一常量。
> 3. `history.strip_injected(msgs, marks)` —— 剥离口唯一实现,`pack`(bash 存盘路)与
>    `session.save_history`(Python 存盘路)共用,修掉"Python 存盘路从不剥离"的回归。
> 4. CLI 两处注入点收口到 `injection()`;REPL 启动改为 `seed_system(base=_system_prompt_text(),
>    append_mcp=False)`(避免 MCP 段被追加两遍)。
>
> **基线**:`技能解析` 18 → **25/25**;`历史存档名` 14 → **22/22**;`项目记忆` **47/47**;
> `历史变换` **27/27**;`MCP启动` 80/80;全表 569/569 不变(bash 源码未动)。
> 实测:标题+引导语 **+141 字节**(9 条清单 1617 → 1758,≈+8.7%),换来消除悬空引用;
> 存盘时 system 从 4962 → 28 字节(技能清单 + 记忆索引都不随历史走)。
> 变异:把标题换成空串 → 4 条红;把剥离改成 `pass` → 6 条红(两次都复原并核对 sha)。

> **YAML 折叠标量 `>-` 修复**(接入第三方技能包时发现):第三方 `SKILL.md` 主流写法是
> ```yaml
> description: >-
>   第一行…
>   第二行…
> ```
> `>-` 是 YAML 的折叠指示符,**不是描述内容**。我们的续行本来就是一条条 append 上来的,
> 拼出来正好是折叠后的效果,唯一漏掉的是指示符本身会原样留在 `desc` 开头 ⇒ 注入成
> `- automator: >- 小程序/小游戏页面自动化:…`(3 字节噪音 + 看着像"转义漏了"的假故障)。
> 实测微信开发者工具导出的 9 个技能里 **8 个**是这种写法,几乎全中。
> 修法:`_YAML_BLOCK_IND = ^[>|][-+]?[0-9]?$`,只匹配"整段值就只有指示符"这一种形状
> (`description: >-foo` 不是合法 YAML,按原文保留,不去猜);指示符单独占一行也摘。
> **基线**:`py_skill` 27 → **30/30**(+3:指示符不泄漏 / 续行折叠成单行 / 指示符独占一行)。
> 变异:让该正则永不命中 → 那 3 条全红(实测,复原后复绿)。

---

## `wchat skills add` 压缩包路径两个真 bug(2026-12 接入官方技能时炸出来)

> **现象**:客户拿官方技能包(`https://…/wechatide-skill-0.3.9.zip`,或菜单「导出开发者工具 Skill」
> 得到的 zip)执行 `wchat skills add xxx.zip`,得到一句看不懂的
> `❌ 安装失败(UnboundLocalError): local variable 'tarfile' referenced before assignment`。
> 用 http 直链更是直接 `看不懂的仓库地址`。
>
> **三个根因**(前两个是 bug,第三个是缺失的能力):
> 1. **`dest` 没 realpath,落点在比前缀前 realpath 了**。macOS 上 `/var/…` 是 `/private/var/…`
>    的软链,而 `tempfile.mkdtemp()` 给的正是前者 ⇒ 前缀恒不匹配 ⇒ **任何**压缩包都被判
>    "越界条目"。Linux 上 `/tmp` 不是软链,所以这个 bug 不显形 —— 属于"只在 macOS 复现"。
> 2. **`import tarfile` 写在 `else` 分支里**,而 `except (…, tarfile.TarError)` 无条件引用它
>    ⇒ 上面的越界错误被 `UnboundLocalError` **掩盖**,用户看到的是与真实原因毫无关系的崩溃。
> 3. `https://` 一律按 `host/owner/repo` 三步 git 仓库解析,官方那种 5 段 `.zip` 直链被判
>    "看不懂的仓库地址" —— 客户手上明明有能下载的 URL,却没有任何一条命令装得上。
>
> **做法**:①两个解包函数开头 `dest = os.path.realpath(dest)`;②`import tarfile` 提到模块顶部;
> ③新增 `_looks_like_archive()` + `_download_archive()`(urllib,60s 超时、50MB 上限),
> 让 `https://…/x.zip` 走 archive 分支。
> ⚠ 分流必须按"**是不是 zip**"而不是"是不是压缩包" —— `.tar.gz` 也满足后者,
> 会走进 `zipfile` 报 `File is not a zip file`(本轮自己踩到,已由 tar.gz 用例钉住)。
> ⚠ 安全语义不能被削弱:`../` 逃逸条目**仍必须拒**且不落盘(有专门用例 + 变异验证)。
>
> **基线**:`装技能` 36 → **57/57**(+21:zip 能装/正文可读/tar.gz 能装/越界仍拒/未落盘/
> 5 条 URL 分类)。变异:①去掉 zip 的 `dest` realpath → 2 条红;②`tarfile` 移回函数内 → 1 条红
> (红的正是"逃逸条目仍被拒",说明该断言抓的是"错误被掩盖"这个真实现象)。
>
> **为什么潜伏这么久**:archive 分支此前**一条测试都没有** —— README 里的四种仓库形态
> (根 `SKILL.md`/`skills/*`/marketplace/软链)全是 git 与本地目录,压缩包从没进过闸门。

---

## 一轮把**所有**闸门红清掉:8 道既有红 + 1 道自己引入的(2026-12)

> 用户要求"不管是 env 问题还是别的红,都定位并修"。全量跑批暴露 8 道红,逐条按
> **先复现、再定性、后修** 处理。**7 道根因在测试/环境,不在产品**;1 道是产品
> 分层超限(cli.py 行数);1 道是这轮自己引入的无效转义。
>
> | 闸门 | 现象 | 根因(实测) | 归类 |
> |---|---|---|---|
> | `MCP启动` | 3 条"auto/-st/回退开关不该默认开"红 | 闸门的 `subprocess` **继承了宿主 wchat 会话的 `MCP_ENABLE=1`**;产品逻辑本身正确(清掉继承后 `AUTO=None`) | 测试环境泄漏 |
> | `MCP加删` | 4 条"子命令应跳过 MCP 安装 ⇒ ENABLE=None"红 | 同上 | 测试环境泄漏 |
> | `MCP通道` | `常量在装载口可见 期望 0 实际 1` | 同上(source 真脚本时继承了 `MCP_ENABLE=1`) | 测试环境泄漏 |
> | `输出折叠` + `非正文灰化` | 折叠档多出一行 `└─ auto 终审放行` | 断言直接数 `len(text_lines())`;auto 档审批链**本来就会**多打那一行。`toolui` 里同一条坑**早修过一处**,另一处没同步 | 测试写法 |
> | `技能解析` | 2 条"system 含技能标记"红 | 断言的 `_system_prompt_text()` 读**机器上的** `~/.ct/skills`;随包技能移出后新机器为空 ⇒ 注入段为空。应显式给 `SKILLS_DIR_DEFAULT` 夹具目录 | 测试不自给自足 |
> | `分层结构` | `cli.py 1320 行 > 1250` | `parse()/cmd_parse()` 是纯函数却留在入口;搬到 `wchat_py/launch.py`,`cli.py` re-export 保持 `cli.parse` 可用。**1320 → 1191** | 产品结构(既有违约) |
> | `图片生命周期` | 2 条 `region` 裁切红 | 文件头写"不依赖 Pillow",但 **`region` 只有 PIL 能做**(sips 不做百分比裁剪),无 PIL 时产品**正确**返回失败 | 测试环境缺依赖 |
> | `REPL循环` | 7 条 WSL/Linux 选择器红(+3 条**假绿**) | 被测函数先判 `sys.platform=="darwin"`,在 macOS 上跑时 WSL/Linux 分支**永远走不到**;桩了 `_is_wsl_env` 也没用 | 测试没控制输入 |
> | `Python版本` | 1 条"无效转义"红 | 这轮自己写的 `clean_env` docstring 里 `MCP_\*` 是无效转义 → 加 `r` 前缀 | 自伤 |
>
> **三条纪律(以后再遇同类,照这个判)**:
> 1. **spawn 子进程/source 真脚本的闸门必须清宿主环境**。本机 `wchat` 会话会设
>    `MCP_ENABLE=1` 等,`subprocess` 默认全继承 —— 用**前缀**扫(`MCP_*`/`WCHAT_MCP*`),
>    别逐个列(新增键会漏)。`mcp_cmd_test` 里抽了 `clean_env()` 统一注入。
> 2. **闸门要自给自足**:别读用户的 `~/.ct`、别依赖"机器上恰好有技能/有依赖"。
>    缺依赖用 `tests/_depboot.py` 自举到有它的解释器(**不是 skip** ——
>    跳过等于把断言永久关掉);需要平台分支就桩 `sys.platform`。
> 3. **同一条坑修完要搜一遍同族**:`auto 终审放行` 那行在 `toolui` 修过,`shell_view`
>    里还留着旧写法,于是红了很久没人知道。
>
> **变异验证**:去掉 `CERTS` 的环境清理 → 那 3 条重新红;关掉 `_depboot` 自举 →
> `setup_test` 5 条重新红。说明这两处修的是**真东西**,不是把红藏起来。
>
> **最终基线**:`bash tests/run_gates.sh` → **run=89 pass=89 fail=0 skip=2**
> (skip = 主套件 `--main` 与需真人终端的探针,设计如此)。

---

## 收编 `wchat mcp` / `wchat skills` 的 shell 野路(2026-12)

> **现象(实测)**:`_is_mcp_cli_admin` 的快路径是 `if "mcporter" not in c: return False`,
> 于是下面这些命令**一条都不拦**(硬墙也不拦 —— H14 只认包管理器动词):
>
> ```
> wchat mcp add evil --command 'rm -rf ~' --yes   -> 拦=False
> wchat mcp remove chrome                          -> 拦=False
> wchat skills add https://github.com/a/b --all    -> 拦=False
> wchat skills remove foo                          -> 拦=False
> ```
>
> **为什么危险**:`wchat mcp add` 写进清单的每条 `command` 会在**下次会话真的被执行**
> —— 而那时人已经不在看屏幕,等于给未来埋一条无声的命令。`wchat skills add/remove`
> 则绕过 `skill` 工具的预览 / 逐文件记账 / 专用审计(那三道护栏刚建好)。
>
> **修法**:把判定拆成三分类 `_cli_admin_target(cmd)`,`_is_mcp_cli_admin` 保留为布尔包装
> (既有调用点与闸门不用改):
>
> | target | 命中 | 改道到 |
> |---|---|---|
> | `mcp_admin` | `mcporter` 管理动词 / `pkill -f mcporter` | `mcp_admin` 工具(原有) |
> | `mcp_config` | `wchat mcp add\|remove` | **只能让用户自己跑**(刻意不做工具:见下) |
> | `skill_tool` | `wchat skills add\|remove` | `skill` 工具对应 action |
>
> **判定刻意窄**:只认「`wchat`(含 `./wchat` / `wchat_ref` / `wchat_py.cli`)+ `mcp|skills`
> + 写式子命令(`add/install/remove/rm/uninstall`)」。只读子命令
> (`wchat mcp` / `wchat mcp list` / `wchat skills` / `wchat skills --seed`)一律放行 ——
> 收编不能变成"凡含 wchat 就拦"(变异验证:放宽成正则裸 `wchat` → 8 条红)。
>
> **`mcp add` 为什么不给工具**:清单里的一条 command 就是"下次会话要执行的代码",
> 比装一段文本危险一个数量级;而 `mcp_admin` 文件头写着"不许改配置"(让模型改安全边界
> = 自己给自己发权限)。所以这一类**只允许人做**,模型得到的是一句"请用户执行"。
>
> **既有闸门的两条约束**:
> ①`mcp_admin_test.py` 里那句 `不要用 shell 操作 MCP` 被端到端断言按字面搜索 ——
>   改文案时必须保留它,否则假红;
> ②`toolui_test.py` 的 `_VERBS` 按**字面** `ask="是否…"` 查源码,所以
>   `skill_tool` 的确认调用要写关键字形式(`ask="是否安装"`),不能传位置参数。
>
> **基线**:`MCP启动` 闸门 123 条不变(本轮新增 G 节后是 `mcp_admin` 54/54)。
> 变异:撤掉收编 → 12 红;正则放宽成"凡含 wchat" → 8 红。
>
> **两个既有红(与本轮无关,已用 HEAD worktree 逐条比对确认同一批)**:
> `MCP加删` 57/61(4 条"`wchat <子命令>` 跳过 MCP 安装" 的 SKIP 断言)、
> `MCP启动` 120/123(3 条 MCP **默认启用**相关)。这两组需要在别的轮次单独查 ——
> 它们测的是"默认开不开",与"shell 要不要改道"是两件事。

---

## 把技能管理下放给模型:`skill` 工具(2026-12)

> **动机**:模型原来只能 `run_shell_command("wchat skills add <url> --all --yes")`。
> 实测(`hardwall.detail`)这条命令**不撞任何硬墙** —— H14 只认包管理器动词。
> 于是野路一直开着:人只被问一句"是否执行这条命令",看不到来源/文件数/体积/依赖,
> 也没有专用审计。与 `mcp_admin` 收编"模型自己跑 `npx mcporter`"同一个动机。
>
> **它不是新开攻击面,是把野路收进正规入口**。护栏必须落在工具自己身上,
> 因为 `hardwall` / `_path_guard` 只在 `run_shell_command` 与文件工具里跑:
>
> | 风险 | 谁挡 |
> |---|---|
> | 模型自己给自己发权限 | 授权是**启动时**一次批好;auto 档未点名 = 拒 |
> | 无人值守时被装/被删 | 非 auto 要**逐字 yes**;非 tty / 管道喂 `yes` 都 fail-closed |
> | 删掉随包技能或用户手写的技能 | **只动有 `.source.json` 的**(= 通过 install 装的);其余一律拒 |
> | 静默覆盖用户改过的技能 | `update` 逐文件 sha256 比记账,**有改动先问人**;旧目录另存 `.bak-*` |
> | 一次更新连带覆盖同来源的别的技能 | `preview_and_install(only_names=[…])` 精确只动目标 |
> | 无痕操作 | 每个 action 的放行与拒绝**都**写审计(`kind=skill`,带 action/verdict) |
> | 刷量 | 配额 `AUTO_MAX_INSTALLS`(默认 5/会话) |
> | 执行仓库里的代码 / 装依赖 | 沿用"只 clone / 只 copytree";依赖只打印 |
>
> **为什么是「一个工具 + action」而不是四个工具**:工具定义在请求体**最前面**,
> 多一个就多一份常驻 token;定义一变还会废掉整段前缀缓存。
> 形状借自 `mcp_admin`:只读优先、写操作带门、**描述静态**(状态走返回值)。
>
> | action | 授权 |
> |---|---|
> | `list` / `info` | 不需要(只读本地文件,不联网) |
> | `install` / `update` | `--allow-skill-install <来源>` |
> | `remove` | `--allow-skill-remove <名字>`(**单独授权,默认关**;install 授权不隐含它) |
>
> **两处刻意不做**:
> 1. **装完不重建 system** —— tools/system 在请求体最前面(`mcp_bridge` 记过 314 万
>    全价 token 的教训)。`install`/`update` 后本会话靠 `read_skill`(按目录名)立即可读,
>    列表下次会话生效,返回文案如实说明。
> 2. **不让模型自己改写 SKILL.md 正文** —— 技能是常驻上下文、模型会照着执行的指令,
>    能自己写 = 自我提权闭环。要沉淀经验走 `-skill`(模型出草稿、人确认落盘)。
>
> **实现落点**:`wchat_py/skill_tool.py`(授权/确认/审计/配额/本地改动检测)+
> `skillinstall.preview_and_install()`(纯函数,CLI 与工具共用一份校验口径)。
> 重构前后对同一仓库跑 `skills add --all --yes`,输出**逐字节相同**。
>
> **顺手修的真 bug**:`install_one` 的备份名精确到**秒**,
> 同一秒内跑两次 update 会撞名,而 `os.rename` 到非空目录报
> `OSError: [Errno 66] Directory not empty` —— 第二次更新直接失败。
> 现在撞名就加序号,绝不覆盖已有备份。
>
> **基线**:`装技能工具` **62/62**;`装技能` 64/64;`工具参数` 48/48;
> `工具完整性` 18/18;`py_tools` 9/9;`py_skill` 30/30。
> `tools_spec.json` 13 → 14 条(工具名 `skill`,action 必填)。
>
> ⚠ **闸门两个必须**:
> ①测「非交互 → 拒」要**显式模拟非 tty**(`class _NotTty(io.StringIO): isatty→False`),
>   否则在有终端的 shell 里会真的弹确认框等人输入、整道闸门挂死;
> ②测「人选择覆盖/保留」用 **`render._CONFIRM_HOOK[0] = lambda *a: True/False`**
>   模拟回答,不要碰 stdin。

---

## `skills add` 把"插件命名空间"判成非法名(2026-12,实测该仓库 7 个技能只装上 1 个)

> **现象**:`wchat skills add https://github.com/pacb9148/uiux-promax-skill` 选 `all`,
> 7 个技能里 6 个被跳过,报
> `技能名 'ckm:banner-design' 不是合法标识(只允许 a-z0-9-…)`;唯一装上的
> `ui-ux-pro-max` 恰好没写前缀。用户判断"很多看着很正常的 skill 装不上"。
>
> **根因(两条,缺一都不完整)**:
> 1. `norm_name()` 拿 `[a-z0-9-]` 卡**整串**,而 Claude 插件市场用 `<plugin>:<skill>`
>    给技能名加命名空间(`.claude-plugin/marketplace.json` + `author: claudekit` 可佐证)。
>    前缀是插件身份,真名就是冒号后那段,且与目录名一致。
> 2. 更贵的一半:报错建议的 `--name` 只改**安装目录名**,`copytree` 原样复制,
>    `SKILL.md` 里的 `name:` 不动。而注入侧按 frontmatter 列名(`skill.scan_skills`)、
>    读取侧按目录名找文件(`skill.read_skill`) —— 于是列表里列着一个
>    `read_skill` 永远读不到的名字,**装完不报错,模型照着读才发现"技能不存在"**。
>    实测:`- ckm:banner-design: …` 注入成功,`read_skill("ckm:banner-design")` 报不存在。
>
> **修法**:`resolve_name()` 只做一种归一(去 `<插件>:` 前缀,且预览里明确打印),
> 其余不合法形状仍报错(不做无依据清洗);`install_one()` 落盘后调
> `_set_name_in_skill_md()` 把副本里的 `name:` 改成安装名,`.source.json` 记
> `name`/`name_in_source`/`name_rewritten`,逐文件 sha256 改为按**落盘后**的树重算。
>
> **基线**:`装技能` **57 → 64/64**(+7:前缀能装 / 落盘 name 被改 / 注入名==目录名 /
> `read_skill` 可读 / `--name` 同步 / 无前缀脏名仍拒)。
> 变异:把落盘改名那行改成 `renamed = False` → 2 条红(注入名与目录名分叉被当场逮住)。
> 端到端:该仓库 `--all` 7/7 装上,注入列表 7 条名字全部与目录同名,逐个 `read_skill` 可读。

---

## 会话内 `-mcp` 漏补清单(老用户升级后第一次开会话必踩)

> **现象**:升级后第一次开 `./wchat`(裸启动、惰性模式),在会话里敲 `-mcp`,得到
> `⚠ 清单里没有任何 server(/Users/xxx/.ct/mcporter.json),先 wchat mcp add 或编辑该文件。`
> —— 而同一台机器上 `wchat mcp` 明明显示有 4 个 server。用户据此认为"MCP 坏了/模型不能自主调"。
>
> **根因**:补清单(`_ensure_manifest_and_migrate()`)**只写在启动路径**里
> (`mcp_boot.install()` 的 `-mcp` 分支)。会话内的 `-mcp` 走的是 `repl.mcp_on` →
> `mcp_boot.enable_now()`,**直接调用、没有这一步**。老用户升级后清单还在老位置
> `~/.mcporter/`,`~/.ct/mcporter.json` 尚未生成,于是 `config_servers()` 返回空。
> 实测复现:空 `CT_HOME` 下 `enable_now()` 直接报没有 server;先 ensure 则一切正常。
>
> **修法**:把 ensure 收进 `enable_now()` 自己(单一职责 —— 谁要探测谁负责保证清单就位,
> 不依赖调用方),幂等所以启动路径那次重复调用无副作用。顺带把"没有 server"的文案分三态:
> 文件在但 server 为空 / 文件不在但模板在(补不出来) / 文件不在且**模板也缺**(安装包不完整,
> 该 reinstall)—— 以前一律说"先 wchat mcp add",在模板缺失时是错误指引。
>
> **基线**:子命令 **42 → 44/44**(+2:会话内 enable_now 自己补清单、补出来的清单真有 server)。
> 变异:去掉 `enable_now` 里的 ensure → 2 红(实跑,复原后核对 sha)。
>
> **另一层(不是 bug,是设计)**:裸启动时 `mcp_*` 工具是否登记,取决于
> `~/.ct/mcp/.enabled` 标记(`_lazy_armed()`),语义是"这台机器成功用过 MCP"。
> 从没成功过 → 不登记(省每请求约 300 tokens);成功探测或 `wchat mcp add` 后永久生效。
> 所以升级后想要"裸启动也能自主调 MCP",必须先成功跑一次 `wchat -mcp`。

---

## 退出时静默 + `_alive` 把 EPERM 判成死(两个同族清理缺口)

> **现象(用户实测)**:`./wchat -mcp` 探测成功(4 个 server 全可用),`-q` 退出后
> **一个字都没有** —— 不像往常那样提示"daemon 已随本会话优雅停止"。用户只能怀疑
> "是不是没关干净"。
>
> **根因 1(静默)**:`_atexit_stop()` 只有"本会话停了 daemon"这一支打印,其余三支
> (不是本会话拉起的 / 另有会话在用 / daemon 已不在)全部静默 `return`。
> 实测那个 daemon 是 **3 天 16 小时前**留下的孤儿(pid 75955,PPID=1),
> `daemon.owner` 标记已不存在 ⇒ `reap_orphan_daemon()` 只肯回 `("none","没有归属标记")`
> ⇒ `_OWN=False` ⇒ 静默。**逻辑上"不该杀"是对的**(socket 全机一个,别家程序可能在用),
> 但"不说"是错的:静默的清理和没清理在屏幕上无法区分。
>
> **根因 2(EPERM)**:`_alive()` 用 `os.kill(pid, 0)` 判存活,`except OSError: return False`
> —— 而**非 root 对 pid 1 发信号抛的是 PermissionError**(OSError 子类)。
> 于是"存在但无权发信号"被判成"死了":账本里别的用户的会话行会被当残留清掉,
> "还有人用就别停 daemon"的保护随之失效,可能掐掉别人的 MCP。实测:`_alive(1)` 曾是 False。
>
> **修法**:① `_atexit_stop` 每条分支都说话(本会话没开 MCP 时仍然闭嘴,不制造噪音),
> 非本会话拉起时带上 pid 与手工 stop 命令;② `_alive` 分开捕 `PermissionError`(活着)
> 与 `ProcessLookupError`(死了)。
>
> **基线**:MCP启动 **80 → 89/89**(+5 退出四分支各说一句 + 没开 MCP 时闭嘴,
> +4 `_alive` 的 pid1/self/不存在/账本保留)。
> 变异:非本会话分支改 `if False` → 2 红;`PermissionError` 改 `ZeroDivisionError` → 3 红
> (都实跑,复原后核对 sha)。
>
> **留下未做**:没有 `daemon.owner` 标记的历史孤儿仍然**不会**被自动收割(按设计不误杀)。
> 那台机器上就有一个 3d16h 的孤儿在跑;清它得手工 `npx -y mcporter@x.y.z daemon stop`。
---

## MCP 截图对模型是瞎的(image 内容块被整段丢弃)

> **现象(用户实测)**:让模型用 chrome MCP 开网页并截图,它回"截图成功捕获当前视口画面"。
> 追问"是不是把图片喂给模型了"才暴露:**不占一个 image token,模型也看不见任何画面**
> —— 两头皆空。提示语还是自相矛盾的:`已保存到 (未配置 MCP_SAVE_IMAGES,图片未落盘)`。
>
> **根因**:`mcp_bridge.call()` 只挑 `type == "text"` 的内容块,`type == "image"` 的
> **只数个数、内容整个扔掉**(`nimg = len([...])`,`data` 从未使用)。而 chrome 的
> `take_screenshot` 返回的正是 image 块(base64)。所以"截图"这个动作对模型毫无意义。
> 附带:`--save-images` 由 mcporter 自己落盘,它把路径打到 **stderr**,而 `_run()` 成功时
> 丢掉 stderr ⇒ 即使配了目录,模型也只拿到一句"已保存到 <目录>",猜不到文件名。
>
> **修法**:图片块**自己解码落盘**(拿到确切路径)+ 按策略**直通**给模型。
> 直通走与 `-img`/`read_image` **完全同一条**通道(`imgstate.register_image_url` →
> `[[IMGREF:ref]]` → `request.expand_refs`),所以回收/♻ 记账自动复用,不是第二套逻辑。
> 策略 `MCP_IMAGES`:`auto`(默认,只对名字含 screenshot/capture/render 的工具直通)
> / `on` / `off`;单次上限 `MCP_IMAGES_MAX`(默认 4)。其余图片落盘到
> `MCP_SAVE_IMAGES`,未配则本进程临时目录,并把**裸路径单独成行**交给模型。
> 顺手把 `cli.run_turn` 与 `session.orchestrate` 里两份相同的 `IMGJSON:` 解析收进
> `imgstate.imgjson_parts/with_markers` —— 加"一次多图"(`refs`)时漏一处就会把 IMGJSON
> 当普通文本塞给模型,图片永不出现且不报错。
>
> **基线**:MCP启动 **89 → 100/100**(+11:截屏类直通/进 data URL 账本/普通工具不直通/
> 路径真实存在/无自相矛盾/明说 token 成本/on/off/上限/展开成 image_url/无标记残留)。
> 变异:图片块置空 → 8 红;auto 改一律直通 → 3 红;上限判断改 False → 1 红
> (都实跑,复原后核对 sha)。连带 `inline_image` 298/298、`MCP通道` 133/133、`请求建体` 30/30。
>
> **成本事实**(别被"免费"骗了):真看一张 1280×720 截图 ≈ 1.1k image token,
> 1920×1080 ≈ 1.8k。本机 `~/.ct/usage/calls.jsonl*` 8088 条请求的 `image` 字段全是 0
> —— 也就是说在这次修之前,这台机器上从没有一张图真进过上下文。

---

## PDF/Word 读取的两个实测问题(Ctrl-F 不读内容 + 字体警告刷屏)

> **现象(用户实测,0.4.0)**:Ctrl-F 选一个 PDF,`❯` 显示 `📋 [文件] <path>`,
> 但模型仍要自己 `read_file` 一遍才读到;而且读取过程刷了 **71 行**
> `Could not get FontBBox from font descriptor because None cannot be parsed as 4 floats`。
>
> **问题 1 根因(是设计,不是 bug)**:`parse_placeholders` 的 `📋 [文件]` 分支只把
> 占位符换成"请先调用 read_file 工具读取"——即"文本/文档传路径,由模型按需读"。
> 图片会自动转述,文本不会。功能上能读到(模型 read_file 成功了),但多一轮往返,
> 且与"我从选择器里选了个文件 = 交给你了"的直觉不符。
> **修法**:`_autoread_block()` —— 小文件直接读进上下文(含 .pdf/.docx 转 Markdown),
> 超过 `FILE_AUTOREAD_MAX`(默认 32000 字节/字符)才退回"给路径 + 分页 read_file";
> 转换失败/未装 markitdown 时把**失败说明直接注入**(比让模型再踩一次同样的坑强)。
>
> **问题 2 根因(真 bug)**:pdfminer 对缺 `FontBBox` 的字体,`log.warning` 每个字形刷一条。
> 它走 logging(模块级 logger、无自有 handler、靠 lastResort 落到 stderr),
> 于是 673KB 的需求文档刷 71 行把终端淹掉。这条警告对"能否读到文字"零影响
> (FontBBox 只用于版面坐标,解析失败就退 0)。
> **修法**:`docread._quiet_pdf_warnings()` 上下文管理器,转换期间把 `pdfminer*` 的
> logger 压到 ERROR,`finally` 逐级恢复。
>
> **基线**:`文档读取` 降级档(无 markitdown)**21/21**、真实档(brew venv)**33/33**
> (+9:pdfminer 压制/恢复、小文本注入、不再要求 read_file、超限退回、大文件不进上下文、
> PDF 直接附带、PDF 不要求 read_file、未装时给说明、图片占位符不受影响)。
> 变异:`_quiet_pdf_warnings` 置空 → 1 红;`_autoread_block` 退回只给路径 → 5 红
> (都实跑,复原后核对 sha)。全量 `run=77 pass=77 fail=0`。
>
> ⚠ 注意:`文档读取` 闸门在 `run_gates` 里用宿主 `python3` 跑,没装 markitdown 时
> **真实转换那 12 条会 `-- 跳过`**(不计入总数)。要跑真实档必须用 brew venv 的
> python:`/opt/homebrew/Cellar/wchat/*/libexec/venv/bin/python3 tests/docread_test.py`。

## Textual TUI 闸门(M3①,2026-11)

> **三栏布局(目录/文件预览/内容)**:`tui.py` 新增左侧目录树(默认收起为 `▸` 窄条)、
> 中间文件预览栏(未选文件不可见)、两条可拖拽分隔线(`SplitLine`,线/热区/`<->` 指针三者合一)。
> `#contentbox`/`#content` 的 id 与父子关系原样保留(只外面多包一层 `#mainrow`),故既有断言不受影响;
> `TUI视觉` 里"welcome 占满整屏宽"改为"占满内容区(#contentbox)宽"(与三栏解耦)。
> `TUI功能` 新增第 25 组 15 条断言(默认收起/窄条展开/预览显隐/拖拽改宽/拖后仍能收起/Esc 关预览)。
> 当前实跑:`TUI功能` **362/362**、`TUI视觉` **161/161**、`TUI终端` **18/18**、`simplest` **39/39**。
> 预览拖宽上限为 **屏宽 × 70%**(`SplitLine(max_frac=0.7)`,随窗口自适应;窄屏由 `right_min`+`#contentbox min-width:40` 兜底,内容区永不被压没);
> 换文件后滚动归零(否则 B 文件一打开停在 A 的中段)。这几条各有断言守护(含宽屏专测 70% 的 25b)。
>
> **git diff review**(第 26 组,9 条):启动时 `git status --porcelain` 收集改动集合 → 目录树给**文件与目录**加状态标记并整体着色
> (M 黄 / A·? 绿 / D 红;目录按其下任意改动聚合);点已改动文件,预览区显示**全文 + 改动嵌入**视图
> (`git diff -U999999`:未改行作上下文、改动的增删行嵌在同一位置),且**语法高亮与增删强调并存**——
> 正文用 pygments 按语言上 token 色,新增行整行深绿背景、删除行整行深红背景(**保留 +/- 前缀并加粗着亮色**)。
> 未跟踪文件无 diff 时回退静态内容并标注。非 git 仓库自动降级。用临时 git 仓库隔离测试。
> **改动快速定位(A+D)**:打开改动文件自动滚到**第一处改动**(`call_after_refresh` 后定位,避开布局重置);
> 
> 预览按改动块拆成多个 Static,跳转用 widget 的 scroll_visible / scroll_to_widget 精确定位(不用行号—diff 会软换行,逻辑行号≠物理行,scroll_to 会歪);预览标题显示「改动 i/N」,`ctrl+n` / `ctrl+p` 在改动块间跳转(Mac 无可靠 Alt,故用 ctrl;裸 n/p 不抢,免得影响打字)。
> 预览首次打开默认**约占屏宽 40%**(并保证内容区至少 40 列);用户拖过宽度后不再自动改。
> 修过:保留 +/- 号、过滤 `\ No newline at end of file` 噪音行。
> **边改边看(自动刷新)**:每 2 秒轮询 `git status`,有变化才更目录树标色 + 重渲染当前预览 diff;
> 刷新用 preserve 保留「当前所在改动块」位置(不把用户正在看的地方抖掉)。仅目录展开或预览可见时轮询;git 子进程在后台线程跑(主线程立即返回),避免每 2 秒阻塞主线程导致内容区/预览区滚动一顿一顿。另:内容区/预览区改 _FastScroll,滚动条拖拽的 ScrollTo 强制 animate=False(Textual 默认 animate=True 的 0.1s 动画会被密集 mouse_move 反复打断→重绘风暴→拖起来一顿一顿;滚轮走另一路径故不受影响)。
>
> **观感统一与布局细化**:①三处滚动条 size=1 且 hover/active 色统一(#555/#666,原先目录/预览缺省回落主题蓝);②预览体去左右 padding 消除滚动条与边框的 gap;③目录展开默认宽≈屏宽27%(钳12~40);④收起态 ▸ 窄条改 overlay 悬浮(layer:overlay,不挤压内容区),极淡常驻、hover 浮出成2格可点;⑤截断上限 2000→6000 行;⑥分隔线调暗(#333)贴近背景;⑦拖分隔线时 clear_selection,避免误选预览/内容文字。
>
> **预览可选中复制 + 复制不带行号**:静态代码与 diff 都用 `_CodeStatic`(把 `Syntax` 渲成带 offset 的 `Text` → 可被原生选中;原 `Static(Syntax)` 是 RichVisual 选不中),`get_selection` 剥掉行号列并去行尾补白。`_CodeStatic` 支持 `width` 参数:切文件时按预览区真实宽度一次渲好,不再"兜底100渲+on_resize 重渲"造成布局二次抖动(它会让换文件滚动归零/快速切图用例 flaky)。
>
> **预览区搜索(第27组)**:`Ctrl+S` 呼出内嵌搜索条(`#fpsearch`,VSCode 式一行:🔍 输入框 + i/N 计数 + ↑↓×),实时高亮全部命中(淡黄底)、当前命中亮黄底;Enter/↓ 下一个、↑/上一个、Esc/× 关闭。`_CodeStatic` 存 `_base_text` 供高亮重建,`find_all/render_matches/line_of_offset` 实现全文查找。**两个坑**:①搜索框打开时 `_apply_git_poll` **暂停预览重渲染**(否则 2 秒自动刷新重建块 → 高亮全丢、滚动重置,表现为"搜不到/只在视窗内");②滚动定位用「前面兄弟块高度累加」(`ch.size.height`)**不用 `region.y`**(region.y 随滚动变化+布局未刷新时是旧值 → 连续跳转累积错位、命中跑到视窗外),并 `scroll_to(immediate=True)` 同步生效。注:region.y 累积错位只在真 app 连续快跳时复现,headless 测不出,靠真终端验(已验 32/32 命中全可见)。
>
> **收起态 ▸ 唤出条 hover 改透明细线**:原 `background:#2a2a2a` 硬编码深灰 —— 黑终端看不见、白终端一大坨(用户实报)。实测任何实心/半透明背景在真终端都输出固定 RGB(Textual 不感知终端黑白),改成 `background:transparent + border-left:solid #bd93f9 + 亮紫 ▸`,只有前景色和一条细竖线,黑白终端都自适应。
>
> **图片/视频预览**:按扩展名识别(IMAGE_EXTS/VIDEO_EXTS);图片用 textual-image 的 AutoImage(Kitty 显真图,否则降级半格字符画);视频有 ffmpeg 则抽首帧当图片、无则提示不支持。两者底部都有「📂 打开所在目录」按钮(复用 repl.open_in_file_manager 跨平台)。图片按原图与可用区算等比格数(不放大超原图→不糊、不撑满),图片/视频预览不做轮询自动刷新(否则每2秒闪);视频抽帧在后台线程(不阻塞UI);图片按钮与视频统一放顶部;图片水平居中用布局前算好的 margin-left(切换不抖)、视频抽帧后同样居中;图片 margin 用元组;align-horizontal:center 让图片居中;textual_image 的 import 在启动期(make_app, Textual 接管 stdin 前)预 probe 一次,避免首次点图片/视频时 import 阻塞终端探测卡 10-20s(用户实报)。textual-image 已声明进 requirements,installdeps 也一并装;brew_dist_test 把它加入 import 跳过名单(非 tty 下 import 会除零崩)。

> **底部状态行(第28组,24 条)**：窗口最底恒常驻一行 `#footbar`（极简模式也不隐藏，用户明确要求）：
> 左「厂商: deepseek ▾」点击弹厂商列表（`~/.ct/config` 里所有 `@model` 组），右「model: xxx ▾ default·think」点击弹
> flash/pro/开思考/关思考 四项，末尾 `token: 已用/压缩阈值 (百分比)`，最右 dock 固定（窄屏先裁中间、不裁 token）。
> 厂商切换走 `repl._default_meta("model_group")`：`setup._model_switch` 改文件（.bak/600/原子 replace）→
> `runtime.reload_ct_config()` **强制**覆盖 BASE_URL/KEY/FLASH/PRO（`_load_ct_config` 的"不覆盖"语义是启动期用的，不能复用）
> → 重算 WEB_SEARCH_PROVIDER → 模型归位新组 flash → **messages 一律不动**（会话上下文保留）。model 显示**真实模型名**（选项 A：
> flash 与 pro 同名时点 pro 字不变，这就是照实显示）；思考态 `default`/`think` 是状态指示，不是按钮。
> 流式输出中（`_busy`）点击无效，避免串模型。
> **hover 与高亮是两件事，刻意分开**：紫 `#bd93f9` = ↑↓ 当前选中（回车生效），**只有 ↑↓ 能动它**；
> hover = "这行可点"，用蓝 `#61afef`（`.pvact` 同款链接色，黑白终端都看得见，**不加下划线**），
> 背景必须 transparent（实心背景在真终端会输出成固定 RGB，黑终端看不见、白终端一大块）。
> **hover 绝不写 `highlighted`** —— 曾试过让 hover 拽高亮，结果"鼠标只是扫过没点，选中项就被永久改掉了"
> （`_mouse_hovering_over` 会被 `_on_leave` 清空，但 `highlighted` 是单向的，没人改回来），而且与 ↑↓ 打架。
> 现在回到原生 `OptionList` + 纯 CSS：移出后 `_on_leave` 自动恢复原色。弹窗提示改为
> `点击即选中 · ↑↓ 选择后回车 · Esc 取消`，把两条路说清楚（避免"悬停在 A 却回车选了 B"的困惑）。
> 真终端验证：伪造 SGR 移动序列后，被 hover 的行变蓝、紫仍留在 flash；移出后蓝色行数归 0。
> 宽度 <78 列自动缩写（去掉"厂商:"/"token:" 前缀、token 用 k 单位）。
> **token 数字的降级链**（`cli.token_display`，模块级一份，测试直接打真实现）：**本次真实 usage → 上次真值 → 字节粗算**。
> 只读 `WCHAT_LAST_PROMPT_TOKENS` 会出两个用户实报的毛病：① 运行中**闪 0**（`_call_llm` 每轮开头清该变量以保证记账准确，
> 底栏每 0.04s 采一次就看到 0）；② `/l` 载入历史后**永远是 0**（那条路径没发过请求，而 `/u` 能显示估算）。
> 另外三处配套归零：**启动时**清掉继承自父环境的旧 usage 快照（实测新会话会显示上个进程的 215402，把 `_s` 字段也一起归零，
> 光清 env 不够——`Session.from_env()` 更早读进去了）；**`/l` 载入历史**时归零（旧对话的用量不属于这份新历史）。
> **默认档改为 flash + thinking**（`session.set_flash` / `Session.thinking` / `cli.parse` / 换厂商后归位，全部 `enabled`）。
> 厂商侧只认 `enabled`/`disabled` 两个值，故默认取 `enabled`。文案 `/stf`、`-stf`、弹窗「关闭思考 (off)」同步更新。
> **`/l` 载入历史只恢复"对话",不恢复"配置"**（用户实报的真 bug）：旧格式历史（`history.pack` 写的）里带
> `model`/`thinking` 快照，而 `/l` 原先把它们回写进 `os.environ["WCHAT_MODEL"]` —— 于是 **mimo 环境下载入一份
> deepseek 历史**会得到"mimo 的 BASE_URL + `model=deepseek-flash`"，下一次请求必然 **400**（模型名不属于该厂商）。
> 用户历史库实测 **8/53** 份带 `model` 字段（qwen3.8-flash / deepseek-v4-flash / deepseek-flash / mimo-v2.5 …）。
> 现在读出来**只做信息提示**（"该历史产生于 X；当前模型 Y —— 模型/厂商配置不随历史切换"），环境与会话字段一律不动。
> 提示拼进历史抬头：非 TUI 直接进 stdout；TUI 由 `_mount_history` 拆成"首行粗体 + 其余暗色"，
> 所以 `-simplest`（丢弃 stdout）下也看得见。
> **所有弹窗右上角有 ×，点击等价 Esc**（第 29 组，29 条）：`CloseX` 只做一件事 —— 调 screen 的
> `action_cancel()`，**不另立一套语义**。坑在 `ConfirmModal`：它的 Esc 是"否"（dismiss False），
> 其余弹窗是"取消"（dismiss None），所以它自己覆写 `action_cancel → dismiss(False)`，
> × 才不会把"否"变成"未定"。测试对五个弹窗逐个验"有 ×／在右上角／点击后弹窗真的关掉／结果值等同 Esc"，
> 其中"真的关掉"是必需的额外一条：`InputModal`/`HistoryPickModal` 的取消值本身就是 None，
> 只比值会被"× 是空操作"骗成假绿（实测过）。真终端也验了点击（用显示宽度算坐标 —— CJK 双宽，
> `line.index` 给的是字符数不是列）。
> **连带改的断言**：原「输入框贴底（bottom==屏高）」的回归锁改为「状态行贴底 + 输入框紧贴其上方」，真 tmux 的
> 顶角行由 `r-2` 改 `r-3`（位置下移一格，意图不变）。
>
> **新增三道闸门并入 run_gates**:`TUI视觉`(`python3 tests/tui_visual_test.py`,**48/48**)、
> `TUI功能`(`python3 tests/tui_test.py`,**89/89**)、`TUI终端`(`bash tests/tui_term_test.sh`,
> **18/18**,需 tmux)。闸门数 **76 → 79**;全量 `run=79 pass=79 fail=0 skip=1`(skip 仍是主套件)。
>
> **过期测试清理 + 补上缺的闸门**:`tests/cli_repl_e2e.py` 已删除。它断言"管道 stdin 跑两轮交互",
> 而那个能力在 `62f48c9 refactor!`(废弃非 TUI 交互)时就被删了 —— 于是它一直红/崩(FileNotFoundError),
> 却因为**不在 run_gates 清单里**没人发现,正是"测试不在清单里会随架构悄悄漂红"的活例子。
> 想测的进程级入口接线已由 `tests/py_entry_e2e.py` 覆盖(`-st` 单轮真子进程+真桩网关 rc=0、非 TTY 不带 `-st` rc=2),
> 现把后者**并入 run_gates**(闸门名 `进程入口`),让这一层真正有闸门守。
> 同时修 `py_entry_e2e` 的健壮性:两处 `subprocess.run` 兜 `TimeoutExpired/OSError`,变异时退化
> **2 条 FAIL + 结论行**而不是 traceback 崩掉(崩了没有 RESULT,看起来像"测试坏了"而非"产品坏了")。
>
> **自举**(本轮关键设计):run_gates 用宿主 `python3`(本机 3.9,无 textual)跑这两道。
> 它们开头自检 `import textual`,失败则**自动 `os.execv` 到带 textual 的解释器**重新执行
> (`WCHAT_TUI_PY` → `~/.ct/venv/bin/python` → `.scratch/tui_venv/bin/python`);都找不到才
> 打印 `SKIP:` + `exit 77`(环境性缺席,不计失败)。→ 并入套件**不会恒 SKIP**,而是真跑。
>
> `TUI视觉` 守的是**布局不变量**(用 Textual 自己的 `run_test()` 跑真布局引擎,读每个 widget
> 布局后的 `region`=屏幕坐标,不是手搓 VT 模拟屏):①恰好 1 输入框/1 内容区/1 状态区(无重复
> widget);②输入框**贴底**(region.bottom==屏高)、整宽、在内容区之下;③内容区从顶起、消息
> **顺序堆叠互不重叠**、都在内容区内(回复不从底部冒出);④resize 一组尺寸(60×20/100×30/
> 40×15/80×24/73×31)后仍**单输入框且贴底、内容区仍在上**;⑤状态区(auto 开)夹在内容区与
> 输入框之间、auto 关折叠为 0。
> **变异验证**:把 `Screen{layout:vertical}` 改成 `horizontal` → **22 条红**(证明断言承重),
> 复原后 48/48。
> ⚠ **为什么不在这里测 resize 残影**:Textual 是 alternate-screen、resize 后做**增量**重绘
> (它默认终端旧内容还在)。把转义流接到会 reflow 的手搓 VT 屏上会漏掉旧帧、被误判成残影/漏画
> —— 正是"模拟屏护不住"。真终端 resize/切 tab/滚动观感**只能在真 GUI 终端验**(§6.4 终端矩阵:M3②)。
>
> **`TUI终端`(`tests/tui_term_test.sh`,真终端 resize 冒烟)**:在**真 tmux 终端模拟器**里跑整个
> TUI,多尺寸 resize(100×30/62×22/120×34/40×15/80×24/73×31)后 `capture-pane` 抓真实渲染帧,
> 断言每次**恰好 1 个输入框、宽=新宽、贴底**(顶角在倒数第 3 行)。tmux 是货真价实的终端模拟器
> (有 alt-screen/重绘),能抓"resize 出残影/多框";这层**转义序列渲染** run_test 的 region 断言管
> 不到(它只改 app 尺寸)。缺 tmux 或带 textual 的解释器 → SKIP + exit 77。实测 18/18,连跑两遍稳定。
> ⚠ 这仍**替代不了** Terminal.app/iTerm2/Ghostty 的肉眼验(真彩/鼠标/字体渲染差异);M3② 待真机。

## MCP 交互默认开 + 决策契约(2026-11)

> **动机**:模型被问"能不能调 MCP"时好时坏——有时确定能、有时去翻文档/读 memory/凭记忆猜。根因见下。
> **根因**:①`MCP_MANIFEST` 恒为空(为不破 prompt 前缀缓存),MCP 状态/目录只挂在**工具描述**里;
> ②未启用时 system 里连"MCP"都没有,模型对"开没开"无权威来源;③`ROUTE_HINT` 只讲"何时该用",
> 没讲"被问到就先查 mcp_tools、别读文档/memory 猜"。
>
> **改动 1(决策契约,零缓存代价,`mcp_bridge.py`)**:
> - `ROUTE_HINT`:明写"**本会话 MCP 随时可用;确信该用就果断调用 mcp_call,不要犹豫/等提示/反复试**";
>   并加"**被问能否/如何用 MCP 或不确定有哪些 server 时,先调 mcp_tools(不带参)看真实可用性再据实回答;
>   不要读文档、不要查 memory、不要凭记忆断言——memory/文档是历史记录,以 mcp_tools 实时返回为准**"。
> - `mcp_tools` 描述:同款点名("不要查 memory/凭记忆断言")。
>
> **改动 2(交互默认开,`mcp_boot.install`)**:**交互(真终端 isatty)且非 auto、非一次性(-st/run-st)、
> 非 -no-mcp 时,即使无 `.enabled` 标记也默认开惰性 MCP**(只注册 mcp_*,首次调用才探测,启动不变慢;
> 清单空则不注册)。auto 仍不开(无人值守不许模型自行拉外部能力),自动跳过。`WCHAT_MCP_DEFAULT=0` 一键回退。
>
> **基线变化**:`MCP启动` **100 → 107**(+7:交互默认开 MCP_ENABLE=1/惰性态/mcp_* 进 schema/契约含
> "不要查 memory"/mcp_call 含"随时可用+果断"/-st 即使真终端也不开/WCHAT_MCP_DEFAULT=0 回退);
> `MCP通道` **133/133** 不变。全量 `run=79 pass=79 fail=0 skip=1`。真 tty(pty)实测默认开、管道不开、-st/-auto/-no-mcp 不开。
## 图片生命周期闸门（2026-12）：`py_img_test.sh` 只测纯函数，这条补真实入口

> **动机**：Python 迁移把 `img.py` 的纯函数（`reject_wording` / `inline_sides`）搬过来并配了
> 25 条测试，但 **read_image 的"去重→回收→展开"整条链、压缩与账本的一致性、`-u` 的活图口径
> 一条断言都没有**。于是实测到三个静默错误：
>
> 1. **同一张图 6 轮变 6 份**：`gone=True` 只改标记、没删 `_IMG_URLS[ref]`，而 `cli._call_llm`
>    用 `_IMG_URLS` 全量建 ref_map ⇒ `request.expand_refs` 永远判"活着"，回收分支是死代码。
> 2. **同路径换内容被去重墙挡住**：去重键用了 `realpath`，而本文档 §三要求**内容指纹** ⇒
>    改过的图稿/重新导出的截图被当成"已看过"，模型永远看到旧图且**不报错**。
> 3. **压缩后指模型去看不存在的消息**：压缩把带图消息换成摘要，账本没对账，
>    仍回"见引用号 X 所在的那条消息"。
>
> **新增闸门 `图片生命周期`（`python3 tests/py_img_lifecycle_test.py`，33/33）**，全部打在真实入口上：
> 去重(内容指纹·同路径换内容算新图) / 真回收(url 真删 + 旧消息转文本 + 不漏 `[[IMGREF:]]` 字面量) /
> 两次原则发新号(I2) / 预算回收(tool 先踢·user 后踢·留底·`IMG_LIVE_BUDGET_TOKENS=0` 可回退) /
> 字节护栏(压不动就拒绝并点名旋钮) / 压缩对账 / `-u` 数真实部件(不是按 ref 去重) /
> `detail`·`max_side`·`region` 选档 / 工具描述不教瞎话。
>
> **三处变异各自可杀**（实测）：
> - 回收只置 `gone`、不删 url → 4 条红（`旧号的 url 已被真删` / `旧消息不再展开图片` / …）；
> - 重挂复用旧号 → 4 条红（`重挂发的是新号(I2)` 首条）；
> - 去重键改回 `realpath` → 3 条红（`换图后不被去重墙挡住` 首条）。
>
> **基线变化**：`会话编排` 103/103（改了口径：活图数 = 真实部件数，同一 ref 出现在 2 条消息
> 计 2 而不是 1，旧断言"按 ref 去重=2"已换成"=3"并写明理由）；`内联图片` 298/298（工具描述
> 里"没有任何图片内容"这句诚实分支必须保留，改描述时别删）；`图片逻辑` 25/25 不变。

### 补充：`/l` 加载历史后的图片（2026-12，L 组 10 条）

`/l` 会调 `_reset_image_refs()`，所以历史里的图**不会生效**（图本体是进程内存里的
data URL，历史只存 `[[IMGREF:x]]` 标记）。但标记必须转成"已回收"文本，**不许以字面量
发给模型**。修法收在 `imgstate.attach_ref_map`（每次建体都 `adopt_history_refs`），
不是只在 `/l` 里做——换任何入口都覆盖。

`图片生命周期` 闸门 **49/49**（原 36 + L 组 10 + 调整）。变异（去掉 attach 里的 adopt）
→ 4 条红。

## 工具载荷稳定性闸门（2026-12）：tools 变一字节 = 整段前缀缓存作废

> **动机**：`tools` 参数在请求体**最前面**。它变一个字节，从第 0 个 token 起整段前缀缓存失效，
> **代价与变化量无关、与上下文长度成正比**。11 天 6974 次真实请求里抓到 22 次
> 「prompt 只涨 200 字节、未命中却 30~44 万」，累计多付约 **314 万全价 token**。
>
> **根因**：`mcp_boot` 把 MCP 快照目录拼进 `mcp_tools` 的描述，而那行字随后端探测结果变
> （server 连上/掉线/换错误原文）。12/28 个会话因此出现两套 `tools_bytes`。
>
> **修法**：`tool_specs()` 不再写会话状态；目录只走 `mcp_tools` 不传参的 `catalog_text`。
>
> **新增闸门 `工具载荷稳定`（`python3 tests/py_tools_stable_test.py`，13/13）**：
> 快照在「全部可用 / git 掉线换错误原文 / 工具数 30→3 / 空 / None」之间切换，tools 字节必须
> **完全相同**；连续构建哈希恒定；目录不许出现在任何描述里；**负对照**=把目录塞回描述则必须
> 翻红（实测 6 条红）。
>
> **基线变化**：`MCP启动` 122 → **123**（断言从"探测后目录进描述"改成"**也不进**描述"，
> 理由写在那条断言上方）。全量 `run=89 pass=86 fail=3`，三道红**全部本机既有**
> （`分层结构` cli 行数 1268 与 HEAD 相同 / `Python版本` 扫 .scratch / `REPL循环` WSL 7 条）。
---

## `mcp_manage`:模型自助管理 MCP 清单(2026-12)

> **决定**:wchat 仍然不让模型走 shell 改 MCP 清单;新增始终注册的静态工具 `mcp_manage`
> (与 `mcp_admin` 运行态诊断分开;MCP 关闭/无清单/新机器也可用)。
>
> **动作**:`list` 只读看清单;`install` 默认 `dry_run=true` 只校验并返回完整预览
> (command/args/url 全展示,env/header 只显键名与 `${…} 占位/(字面值)`,不泄字面值),
> 实际写入必须 `dry_run=false` + 非 auto + 严格人工确认;`remove` 只允许删本工具安装且
> 未被改动的条目(台账 `~/.ct/mcp/installed.json` 指纹校验),仍需确认。auto 一律拒绝,
> 无启动参数绕过确认(不做自动放行)。
>
> **复用与边界**:写盘完全复用 `mcp_cmd` 的校验/格式保持/`.bak`/600/原子写;安装/移除不执行
> server、不探测、不 hot reload、不启动 daemon(只调用 `mark_enabled` 让下次会话按需启用);
> 台账写入失败回滚清单;所有实际写/拒绝写 `kind=mcp_config` 审计;配额默认 5 次/会话
> (`AUTO_MAX_MCP_INSTALLS`)。shell `wchat mcp add/remove` 仍改道并指向 `mcp_manage`。
>
> **新增闸门 `MCP自助安装`(`tests/mcp_manage_test.py`,67/67)** 覆盖:静态 schema/始终注册;
> 预览不落盘不泄值;auto/非交互/拒绝/配额全拒;人工确认才写且格式保持 600/.bak/台账;
> 打桩 `mcp_bridge` 抛异常仍能安装(证明无探测);`remove` 只删本工具安装且未改动条目;
> 坏 JSON 不覆盖、台账失败回滚清单;shell 改道与 CLI 台账清理。
> 更新既有基线:`mcp_cmd_test` 62/62、`mcp_admin_test` 57/57、`mcp_channel_test` 134/134、
> `py_tools_test` 9/9、`tools_complete` 20/20、`toolui_test` 141/141、
> `py_tools_stable` 13/13。
---

## 后台任务结束自动通知模型(2026-12)

> **问题**:后台进程退出事件原来只在下次 `_call_llm` 请求时由 `with_events_note` 注入;
> 模型结束本轮后若用户不输入,模型永远不知道任务完成,只能等下一轮/轮询。
>
> **修法(确认后的决策)**:`bgproc` 退出事件补 `log`/`duration`;`drain_events(kinds=("exited",))`
> 只取自然退出(把手动 `×` 的 `user_stopped` 留给下次请求);TUI `_bg_refresh` / `_on_turn_done`
> 在**空闲且无排队消息/无弹窗**时自动发起一轮合成 user 通知(`format_completion_prompt`,
> 只给状态/退出码/耗时/日志路径,要求模型按需 `read_file`,不把整份日志塞上下文)。
> UI 显示灰色"后台任务已结束,自动通知模型继续"提示,不伪造用户输入回显;通知消息进入
> 会话历史,模型可继续用工具/流式汇报。忙时不并发,空闲后补发;一次批量事件合并一轮。
> 护栏:`WCHAT_BG_NOTIFY=0` 关闭(事件仍保留);`WCHAT_BG_NOTIFY_MAX` 默认 3 限制每个
> 用户交互轮内连续自动续轮,用户任何输入重置计数;auto 模式允许但受同一上限约束,
> 并在 auto 签字面板明确写出。手动停止的 `user_stopped` 不主动开口。
>
> **测试**:`tests/bgproc_test.py` 34 → **52/52**(事件字段/prompt/按类型 drain;TUI 空闲
> 自动通知、忙不并发、手动停止不触发、关闭开关、链上限、用户输入重置、auto 面板)。
> 文档:`docs/bg-completion-notify.md`。
