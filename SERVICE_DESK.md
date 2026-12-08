# 服务台 × 到场控制台：版本化路线依据与现场激活回放

本轮在既有离线读本（`reading_room/`，原始提交 `5e7525e`）之上，新增一条
**“读本端出依据 → 到场控制台做决定与激活动作 → 注册表留痕”** 的运行链，
回答题面问题：

> **离线指引已经出纸，现场封闭半条走廊后，服务台还能激活哪条路线？**

答：在本轮的模拟场馆图上，旧纸（甲信 base 地图的西廊坡道绕行
`gate→lobby→west_a→west_b→venue`）所依赖的**西廊南半段**被值班封闭通知
关闭后，控制台仍可为行动不便来客真实激活**东廊两段全程平层路线**
`gate→lobby→east_a→east_b→venue`（依据随信文字方向 + 入口缓坡），
全程无阶；普通来客的公共图楼梯近路不受西廊封闭影响，照常激活。
若连无阶路线都不存在，控制台不臆造路线，而是开一张持久化的
**等待转护送有效单**，合格到场者在资源/复核就绪后仍被受理。

所有结论都由可复跑的代码与测试支撑：

```bash
# 全量测试（原 34 + 新增 20 = 54）
python3 -m unittest discover -s tests

# 端到端回放（写出 basis、旧纸、凭证、名单、状态、事件日志、转录、摘要）
python3 tools/desk_demo.py /tmp/desk_demo_out
#   → 断言 39/39 通过；产物含 TRANSCRIPT.txt / summary.json / 各场景 roster.md

# 只读参照工作树里复核附带的单向走廊例（原始提交，未被本轮改动污染）
PYTHONPATH=/workspace/.worktrees/original \
  python3 /workspace/.worktrees/original/baseline_checks/directed_walk.py
```

本轮一次真实回放的完整转录归档在
[`docs/desk_demo_transcript.txt`](desk_demo_transcript.txt)，机器摘要在
[`docs/desk_demo_summary.json`](desk_demo_summary.json)；工作树核验记录在
[`docs/worktree_verification.md`](worktree_verification.md)。

---

## 1. 先核前提：旧指引确会随信内地图改变（挂工作树 + 单向走廊例）

按题目要求，为原始提交挂了一个 detached 工作树
`.worktrees/original`（指向 `5e7525e`），本轮新代码只写在主检出
`/workspace`，工作树保持原始材料。在**工作树自身的代码**上运行附带的
单向走廊例 `baseline_checks/directed_walk.py`（加载路径已用
`reading_room.__file__` 证明落在工作树内），并直接对照 base / 修订两份
随信地图签出甲信 A-101 无障碍路线：

| 地图版本 | 西廊入口边 | 无障碍签出路线 | 依据 |
|---|---|---|---|
| `issue.json`（`map_a`） | `lobby ↔ west_corridor` 双向 | `gate→lobby→west_corridor→venue` | 纯 `letter_map` |
| `issue_revised_map.json`（`map_a_revised`） | 改为 `west_corridor→lobby` 单向 | `gate→lobby→east_corridor→venue` | `letter_map`（入口缓坡）+ `letter_text`（东廊平层） |

两次路线都 `has_stairs=False`。结论：**已出纸的旧指引只是某个地图版本的
快照，地图一变，新签出的指引就变；纸本身不会变。** 因此现场安全决定不能
取决于来客何时拿到纸，只能取决于当前版本的路线依据与现场状态——这正是
下面两层的分工。

## 2. 读本端：把“实际地图支持的方向 / 适用人群 / 版本”写成可核验依据

新增 [`reading_room/basis.py`](../reading_room/basis.py)（纯标准库，不联网），
并在 CLI 增加 `basis-export` 子命令：

```bash
python3 -m reading_room.cli basis-export \
  --edition work/desk_demo/world/edition_base \
  --output /tmp/basis_base.json --map-variant desk-base \
  --checkpoint gate --checkpoint lobby --checkpoint east_a
```

产出的 `route-basis/1` 文档（示例见回放目录 `world/basis_base.json`）包含：

- **实际地图支持的方向**：`documents[]` 内嵌每份已交付说明的完整边图
  （端点、`access`、权重、`one_way`、备注、`step_free` 标记）与散文 notes；
  `certificates[]` 对每封信 × 每个活动号 × 两种模式各出一张路线证书，
  含有序节点/边序列、代价、`has_stairs`、所用来源、可直接阅读的
  `directions_text`，以及该证书实际引用的 `source_docs`。
- **适用的人群**：每张证书带 `audience`——`step_free`（行动不便/轮椅人群，
  规划时楼梯边在构图阶段剔除）与 `general`（通用人群，可使用公共图楼梯
  近路），并附中文人群说明；来客档案 `profile` 到模式的映射在
  `service_desk/model.py` 的 `PROFILE_MODE`。
- **版本**：`map_identity`（issue、封存 `edition_id`、随信地图资产
  `asset_id/sha256/original_url/变体标记 map_variant`）、`version`
  （`issue@map_variant`）、内容寻址的 `basis_id`
  （`RB-<issue>-<variant>-<内容哈希>`）和覆盖全文档的 `checksum`
  （`sha256:` 规范 JSON）。

**可核验**：`basis.verify_basis(doc)` 重算校验和，并从证书内嵌图按原优先级
重新 Dijkstra，逐张比对有序边序列与楼梯标志；任何篡改（测试里改一个端点）
都会抛 `BasisError`。控制台 `ingest_basis()` 只接受通过校验的依据。
地图只改一条单向边时，`basis_id`/校验和随之改变；同一版地图重复导出内容
一致，`basis_id` 不变（回放“恢复地图”一拍利用这一点）。

## 3. 到场控制台：独立持有三类现场权力，消费依据并真正动作

新增包 [`service_desk/`](../service_desk/)，它**只依赖依据契约与
`reading_room.routing` 规划核**，不打开封存版、不联网：

| 模块 | 职责 |
|---|---|
| `basis`（reading_room 内） | 依据的编译、序列化、校验、证书查找 |
| [`service_desk/model.py`](../service_desk/model.py) | 来客、票据、封闭通知（边级 `EdgeRef`，支持 `both`/`directed`）、当班设备、班次与权限、走查单、激活、分段、等待单等记录 |
| [`service_desk/store.py`](../service_desk/store.py) | JSON 快照 `state.json` + 只追加 `events.jsonl` 的注册表；`roster_rows()/roster_markdown()` 是从状态重建的**实时名单读模型** |
| [`service_desk/policy.py`](../service_desk/policy.py) | 在依据图上叠加封闭通知过滤后规划；激活段对“当前依据+通知”的持续有效性复核；分段规格；两种处理策略 |
| [`service_desk/console.py`](../service_desk/console.py) | 控制台：依据摄入、开班/换班、通知受理权限、设备分配、受理、激活/等待、分段签到、复核走查、逐单重估、旧纸守卫 |
| [`service_desk/passes.py`](../service_desk/passes.py) | 模拟入口可用的文本/HTML 通行凭证（版本、令牌、逐段令牌、安全声明） |
| [`service_desk/world.py`](../service_desk/world.py) | 确定性模拟场馆图（每条走廊拆南北两半，使“半条走廊”有精确边范围）+ 班次/设备/通知工厂 |
| [`tools/desk_demo.py`](../tools/desk_demo.py) | 四幕确定性回放（脚本时钟、固定编号），39 条断言 |

控制台独立持有的三样东西都有**权限守卫与审计事件**：

1. **值班封闭通知**：`ClosureNotice` 只能由当前班次
   `closure_authorities`（值班长/安保）受理；陌生提交者触发
   `notice_rejected` 事件并抛 `AuthorityError`，通知不入注册表。
   通知是边级的（西廊南半段 = 封闭 `west_a↔west_b` 与 `west_b→venue`
   两组 passage），换班不解除。
2. **当班助行设备**：轮椅 `WC-01/WC-02`、助行器 `RW-01`、护送员
   `ESC-01/ESC-02` 有 `available/assigned/maintenance/off_duty` 状态与
   `assigned_ticket` 占用；轮椅来客需 1 台轮椅、助行器来客需 1 件助行器、
   需协助来客需轮椅+护送。资源不足时**不发空头凭证**，而是开
   `WaitOrder`（队列序号、原因、所需资源），资源归还后再次 `serve`
   即转为真实激活并记录等待分钟数。
3. **现场复核权限**：走查整段策略要求当前班次 `review_authorities`
   （仅值班长）提交 `Walkthrough(conclusion=certify)`；服务台员提交被拒
   （`walkthrough_rejected`），无走查单直接用 walkthrough 策略激活抛
   `ReviewRequiredError`。

**两种输出都是真实状态转移**：`serve()` 在“当前依据 + 有效封闭 + 人群模式”
上规划——有路且资源齐 → 创建 `Activation`（whole / segmented /
walkthrough 三种方法）、分配设备、生成带令牌的凭证、票据转 `active`；
无路或资源缺 → 创建/复用 `WaitOrder`，票据转 `waiting`。每次动作都
`put_*` 后原子写 `state.json` 并追加 `events.jsonl`。

## 4. 回放如何逐句对应题目

`python3 tools/desk_demo.py` 跑四幕（完整文字见归档转录）：

### 场景一：同一个服务台 —— 开放正常单 → 只改地图 → 恢复地图 → 只改封锁

同一个注册表/控制台（`fidelity/state`），脚本时钟 16:30–17:12：

1. **开放时的正常单**：轮椅来客林岚（T-0001，letter_a/A-101）按 base
   依据激活西廊 4 段（`ACT-0001`，令牌 `PASS-000001`），WC-01 真实占用，
   凭证在模拟入口交付（`pass_handed_at_entrance`）；普通来客赵磊
   （T-0002，letter_b/B-202）激活公共图楼梯近路 `gate→lobby→venue`
   （`ACT-0002`，含楼梯，通用人群允许）。旧纸文件
   `old_paper/guide_A101_stepfree_base.txt/.html` 由读者端
   `render_guidance_*` 真实打印生成，仅留作核对。
2. **只修改进场地图**：摄入修订依据（西廊入口边单向）后 `reconcile_all`：
   T-0001 的 `ACT-0001` 被判定
   `lobby→west_a is not supported by the current basis version`，
   **真实撤销**并新建 `ACT-0003` 走东廊，绑定修订版 basis_id，WC-01
   分配随单延续；T-0002 依据公共图/乙信文字，决定 `kept`。随后守卫
   `force_paper_route` 按 16:20 旧纸西廊段强激被拒（地图已变，方向无
   支持），记 `paper_activation_denied`。
3. **恢复地图**：重导同一 base 文档（basis_id 不变），`replan_ticket`
   真实撤销东廊激活并按恢复依据重新签出西廊 `ACT-0004`。
4. **仅改变现场临时封锁**：值班长摄入 `CL-FID-1`（西廊南半段）；
   重估后 `ACT-0004` 因
   `west_a→west_b / west_b→venue is closed by a duty notice` 被撤销，
   T-0001 改激活东廊 `ACT-0005`（**题眼答案**，最终凭证
   `T-0001_4_FINAL_east_after_closure.txt`）；T-0002 仍 `kept`。
5. **名单不是打印件**：用全新 `RegistryStore`+`OnSiteConsole` 重载同一
   目录，最终激活/状态/设备全部读回；重载后的控制台还对 T-0002 执行了
   真实完结。`roster.md/roster.json` 由状态生成。

### 场景二：闭口通知在出发后才到 —— 选定“分段启用”，处理同一消息与普通单，演示换班

`late/state`，17:00–18:40，**选用办法一：围绕能确认的开放段分段启用**
（办法二在场景三同样实现并演示）：

- 何静（T-0001，轮椅）17:33 按与旧纸同版的 base 依据承诺西廊整段
  `ACT-0001`、借出 WC-01；17:40 带 17:05 旧纸出发；17:50 `CL-3001`
  （西廊南半段）才到；17:51 伪造通知被权限守卫拦下；17:52 按旧纸西廊
  段放行被守卫拒绝（封闭原因）。
- 17:53 `reconcile_ticket(policy="segmented")` 撤销旧整段，新建
  `ACT-0003`，把东廊 4 个确认开放段做成 4 个**独立令牌分段**
  （`ACT-0003-S1…S4` / `PASS-000003-S1…`），第 1 段即时启用；每到
  检查点 `activate_next_segment` + `check_in_segment` 真实推进。
- 同一闭口消息处理普通单周明（T-0002，通用，楼梯近路不经西廊）：
  复核 `kept`，17:59 完结。
- **18:00 换班**：白班值班长 LIN-DA 办理交接（服务台员无权交接，测试
  固化）；ESC-01 置 `off_duty`，晚班新增护送员 ESC-02；交接快照记录
  跨班携带的票据 `[T-0001]`、激活 `[ACT-0003]`、通知 `[CL-3001]`、
  设备占用 `[WC-01]` 与当前 basis_id。随后**新进程重载注册表**，晚班
  值班长 WANG-AN / 员 SUN-YUE 在同一目录继续操作。
- **换班时依旧有效的**：路线依据版本（内容寻址，不随班变）、已启用的
  分段激活与已签到段、未撤销的封闭通知、设备占用、全部票据与事件历史。
- **谁会多等**：18:03 助行器吴桂英（RW-01）、18:05 轮椅许秀兰
  （WC-02）均即时激活并分别于 18:15/18:20 完结还设备；18:08 需轮椅+
  护送的冯德海（T-0005）到场时 WC-01 正为何静使用（18:25 才还）、
  WC-02 为许秀兰使用（18:20 还），控制台开有效等待单 `W-001`
  （`resource_unavailable:wheelchair`，队列 1）。何静四段于 18:25
  全部签到、WC-01 归还；18:26 晚班控制台对等待单再次 `serve`，转为
  `ACT-0006`（资源 `WC-01 + ESC-02`），**等待 18.0 分钟、跨越换班**，
  18:40 完结——“已合格到场者保有随后受理的权利”由状态机兑现。
- **不符合条件的单被真实拦下**：钱多多（T-0006）报出任何已交付信件都
  没有的活动号 `A-999`，`intake` 即记 `blocked`（原因是当前依据无
  `letter_a/A-999/standard` 证书），无激活、无凭证；对 blocked 单再
  `serve` 被拒；名单中保留 `blocked` 行而非悄悄丢弃。

### 场景三：办法二 —— 在场人等走查后的整段安排

同一封闭消息下，纪言（轮椅）用 `walkthrough` 策略：无走查单时
`ReviewRequiredError`；服务台员提交“认证”被 `AuthorityError`；值班长
LIN-DA 提交含参与人、走查边（西廊封闭段 + 东廊备选段）、结论
`certify` 的 `WT-001` 后，控制台一次性创建带 `walkthrough_id` 的整段
激活 `ACT-0001` 走东廊并分配 WC-01。两种办法都只产生无阶路线。

### 场景四：与附带单向走廊例同材料的控制台桥接

回放用 `reading_room.fixtures` 生成**原始 issue1420** base/修订两份
邮箱并导出依据：控制台策略复核确认 v1 西廊激活对照 v2 依据失效；在
base 依据上叠加西廊两条边封闭后，`plan_with_closures` 同样给出
`gate→lobby→east_corridor→venue`。与工作树里 `directed_walk.py` 的
断言形成闭环。

## 5. 测试与核验

- `tests/test_service_desk.py` 新增 **20 个测试**（Basis 契约 5、注册表
  持久化 1、保真回放控制台 7、晚班分段/换班/等待/拦截/走查/无路 6、
  端到端演示 1），全部通过；原 `tests/test_reading_room.py` 34 个测试
  不动且全部通过；合计 **54 个测试 OK**。
- 新增测试在编写过程中真实抓到一个持久化缺陷：分段最后一段签到时票据
  的 `completed` 状态在最后一次 `put_ticket` 之后才翻转，重载会停在
  `in_progress`；已修复（`console.check_in_segment` 调整写入顺序），
  并由 `test_segmented_activation_progresses_across_shift_reload` 固化。
- `baseline_checks/directed_walk.py` 与 `sealed_picture.py` 在主检出与
  工作树两处均通过（运行需 `PYTHONPATH` 指向对应根目录）。
- `python3 -m tools.proof` 原证明报告退出码 0，关键断言不变（封存请求
  6 条、两种阅读顺序日志一致、修订地图轮椅改东廊且无楼梯）。

复跑命令汇总：

```bash
python3 -m reading_room.fixtures                 # 生成原始 fixtures/ 与供图站素材
python3 -m unittest discover -s tests           # 54 tests
python3 tools/desk_demo.py /tmp/desk_demo_out    # 39/39 断言 + 全部产物
PYTHONPATH=/workspace python3 baseline_checks/directed_walk.py
PYTHONPATH=/workspace python3 baseline_checks/sealed_picture.py
PYTHONPATH=/workspace/.worktrees/original \
  python3 /workspace/.worktrees/original/baseline_checks/directed_walk.py
```

## 6. 设计取舍与边界

- **依据是数据契约而非新的规划器**：控制台复用 `reading_room.routing`
  的 Dijkstra/单向/楼梯剔除语义，但只通过 basis JSON 取图与证书，不读
  封存版、不联网；读者端与到场端因此可分别部署、各自留痕。
- **封闭通知按边/ passage 建模**，足以表达“半条走廊”（拆分节点的模拟
  场馆图把半条走廊落成两组边）；真实场馆若有更细的段/门禁，可在
  `EdgeRef` 与 world 配置上扩展，规划核不变。
- **确定性脚本时钟**用于回放与测试；生产接入时把 `ScriptedClock` 换成
  真实时钟即可，所有时间戳字段仍是普通 ISO 字符串，等待时长按时间差
  计算。
- 演示中的人名/设备/通知均为合成数据；注册表是本地 JSON + JSONL，
  无第三方依赖，与原读本“纯标准库”风格一致。
- 旧纸文件按题设保留为事后核对物；系统任何放行决策都不读取纸张的
  签发时间作为安全条件——`paper_ref` 只进入审计历史，真正的激活只认
  当前 basis + 有效通知 + 当班资源 + 权限。
