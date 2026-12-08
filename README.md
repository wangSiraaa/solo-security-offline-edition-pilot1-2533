# 离线邮件读本（阅读室）

给借阅室用的一套**离线**邮件读本：把一期通讯社来件在“到刊时”封存成本地版，
之后读者翻阅、反复切换、打印、关闭任何一封信，**都只读本地文件**，不再访问
供图站。入场指引只从“确有依据的”材料签出：随信文字方向、随信地图及说明、
以及公共图说明；单向通道、仅能爬楼的近路、以及活动方的无障碍绕行，都按规则
处理。

- 纯标准库实现（Python 3.11），无第三方依赖。
- 54 个单元/回归测试；可复跑的演示、证明脚本与三条基线检查。

## 一分钟上手

```bash
# 1) 生成随信素材（wire 邮箱 JSON）与本地供图站文件
python3 -m reading_room.fixtures

# 2) 起本地供图站 + 封存第 1420 期 -> 本地版目录 ./work/edition
python3 - <<'PY'
from reading_room.supply import SupplyStation
from reading_room.wire import load_mailbox
from reading_room.edition import seal_issue
with SupplyStation("supply_station/assets", "work/requests.log") as st:
    ed = seal_issue(load_mailbox("fixtures/issue.json"), "work/edition", base_url=st.base_url)
print("sealed:", ed.edition_id)
PY

# 3) 离线翻阅
python3 -m reading_room.cli browse --edition work/edition --letter letter_a --event A-101

# 4) 打印入场指引（通用 / 轮椅）
python3 -m reading_room.cli print --edition work/edition --letter letter_a --event A-101 \
        --mode step_free --format html --output work/guide_a.html

# 5) 生成整套可拷走的离线 HTML 读本
python3 -m reading_room.browse --edition work/edition --out work/bundle
#    打开 work/bundle/index.html
```

一键演示（含两种阅读顺序对照、两张指引、修订地图场景）：

```bash
python3 tools/demo.py /tmp/demo_out
python3 -m tools.proof          # 纯文本证明报告
python3 -m unittest discover -s tests -v
```

## 选定的交付方案

题目允许两种做法。本读本采用：**到刊时统一领取合格的公共插图，并把该期待用内容
封成本地版**（“封存式”）。理由：

- 公共插图地址对所有订户**相同**，到刊时按路径去重各取一次，供图站只看到“有人
  取过 /public/issue1420/x.png”，无法据此判断是哪位读者。取回后写成本地文件，
  阅读期零请求。
- 按订户分配的图片地址（`/sub/...`）**从不请求**，因此供图站永远学不到读者身份；
  正文中以醒目标注的**替代图**呈现。
- 缺图处置：公共图在封存时取不到（如 404），同样落成**带标注的替代图**，并在
  `edition.json` 的 `substitutions` 与离线读本的“替代插图说明”里明示。

> 另一条可行路线是“完全从文字与随信素材重排阅读版”。本实现取封存式，但在
> `reader.py` 中保留了纯文字/HTML 渲染路径，二者都可离线。

## 隐私规则：按地址归属判定，而非按图片长相

`reading_room/assets.py` 只用**地址命名空间**判定归属：

| 地址 | 归属 | 封存时 |
|---|---|---|
| 信内 `inline` 字节 | 该信 | 直接落地，零请求 |
| `/public/...` | 全期共用 | 每路径取 **一次** |
| `/sub/...` | 单一订户 | **绝不请求**，替代图 |

关键点：**两张“外观相同”的图可以归属不同**。演示里 `letter_a` 的 `promo_a`
（内嵌字节）与 `letter_b` 的 `promo_b`（`/sub/reader_b/promo.png`）是**逐字节相同**
的 PNG，但一个内嵌、一个按订户分配。封存逻辑按 `owner::asset_id` 分键，阅读时
`Edition.assert_visible()` 拒绝跨信读取——长相相同不代表可互相借用。

“只能看见发给它的请求记录”：`supply.py` 的供图站只把 `method/path/status/time`
追加进日志，从不接收读者名、会话或除请求行外的头部；因此“两封外观相同、归属
不同的图”在日志里也只会表现为不同的**路径**，不表现为任何读者身份。

## 同一期刊物，阅读过程不改变供图记录

`tools/proof.py` 实测：封存时 6 条请求；两种截然不同的阅读顺序（不同的翻页、
反复切换、各打印两次、关闭不同信）之后，日志**逐条完全一致**。测试
`OfflineTests.test_two_reading_orders_identical_log` 固化此点，且阅读期根本不再
起供图站也能渲染，进一步证明零请求。

## 入场指引：只签有依据的路线

`reading_room/routing.py` 在**已交付**的通道集合上做 Dijkstra，来源有三：

- `letter_map` —— 随信地图的文字说明（**无障碍绕行的唯一来源**，甲信特有）
- `letter_text` —— 随信文字方向（**可靠、较长、全程平层**，甲乙丙都有）
- `common_map` —— 公共图说明（**仅公共图标出的短楼梯近路**就在这里）

规则：

1. `standard` 模式可用任何通道，故可能选到公共图上的**短楼梯近路**。
2. `step_free` 模式在构图阶段就**剔除此类楼梯边**，所以轮椅读者的指引**绝不**
   把他带上楼；哪怕那是更短的路。
3. `auto` 取“所有已交付材料里代价最低的**有依据**路线”，来源优先级只在**同代价**
   时用于决胜（随信地图 > 随信文字 > 公共图）。因此：
   - 甲信（有地图）：轮椅走地图上的**西廊坡道绕行**；
   - 乙信（仅地址+文字）：轮椅走**随信文字**的东廊平层；
   - 两者都全程无楼梯。
4. 没有依据就不签。起点无任何已交付通道时抛 `RouteError`，不臆造路线。
5. `basis=letter_text` 可强制只用随信文字签出，证明“可靠的随信路线必须可用”
   ——甲乙丙三封信在两种模式下都能据此签出。

## 题目各场景的落点

| 要求 | 实现 / 验证 |
|---|---|
| 三份合成邮件；内嵌图、公共插图、按订户图片地址 | `fixtures.py`：`letter_a/b/c`，`promo_a` inline、`a_only` 等 public、`promo_b/promo_c` subscriber |
| 文字版活动号可选场次 | `events[].event_number`（A-101/B-202/C-303），`browse --event` |
| 打印“从到达门到会场”的入场指引 | `cli print` / `render_guidance_*` |
| 单向通道 | `Edge.one_way`；`OneWayTests` |
| 仅能爬楼的近路 | `access=stairs`，只在公共图；`standard` 会选、`step_free` 剔除 |
| 无障碍绕行可能只在随信地图及说明 | 甲信 `letter_a_map_description()` 仅此一处 |
| 短通道只在公共图、随信文字写的是较长通道 | `common_map_description()` vs `letter_text_directions()` |
| 可靠的随信路线必须可用 | `basis=letter_text` 独立签出（测试） |
| 两封信填外观相同而归属不同的图 | `promo_a`(inline) 与 `promo_b`(/sub) 字节相同、归属不同 |
| 一封有随信地图，另一封只有地址和文字方向 | 甲有 `letter_map`，乙无 |
| 换两种阅读顺序，对照供图记录与两张指引 | `tools/demo.py`、`tools/proof.py` |
| 只更换随信地图及说明，把一条走廊改单向 | `issue_revised_map.json` 仅改甲 `letter_map` |
| 新指引要绕行 | 修订后西廊单向 → 轮椅改走东廊（测试断言） |
| 原信不动 | 修订版乙信逐字段相同（测试断言） |
| 轮椅路线不能仍带他爬楼 | `step_free` 剔楼梯；断言 `has_stairs=False`、无 `[楼梯]` |

## 外校备课素材包：授权跟着归属走，不跟着长相走

两封信里那张**外观逐字节相同**的活动插图，外校能拿到的只有**内嵌那一张**：

| 同貌图 | 封刊后身份 | 可否进素材包 |
|---|---|---|
| `letter_a::promo_a`（信内内嵌字节） | 真实本地文件，SHA-256 可核 | 可由馆方授予教学使用权后打包 |
| `letter_b::promo_b`（`/sub/reader_b/...`） | 只有标注式**替代图**，馆方不持有真字节 | **永远不可授权、不可打包**，构建时按原因排除 |

新增三个模块（纯标准库，包格式为纯 JSON + 图片文件，备课程序无需本仓库即可读取）：

- `licensing.py` —— **封刊侧**。`source_ledger()` 对每个封存素材核对本地文件与
  封存哈希，给出可核来源；`Grant` 记录可派生用途（课件嵌入/课堂展示）、授权年级、
  可装课件版本与有效期；`LicenseCatalog` 是追加式台账，兼任**后续撤销依据**。
  `build_school_pack()` 只接受真实、哈希相符的本地素材，替代图一律拒绝。
- `school_pack.py` —— **备课侧**。`import_pack()` 只凭本校持有的三样东西做判断，
  且三个条件**各自独立**、各自给出拒绝码：
  1. 本校合同（合同里是否签了该 `grant_id`）——`contract_not_signed`
  2. 目标年级（是否落在授权年级窗内）——`grade_outside_grant`
  3. 可装课件版本（本机格式是否在授权格式内）——`courseware_format_unsupported`

  导入成功的素材复制到本地并在 `import_report.json` 保存完整出处（授权 id、
  封存键、归属、原始地址、哈希、有效期、来源包路径）。清单自带
  `manifest_sha256`，篡改即拒绝导入。
- `school_fixtures.py` —— 确定性的学校/授权夹具：正常新学校“伊和中学”（初中
  7–9 年级）、仅高中 10–12 年级授权的“北林附中”，以及一张晚半天才补全的许可。

### 题目各场景的落点

| 要求 | 实现 / 验证 |
|---|---|
| 同貌图分别来自内嵌与替代来源，实际开刊检查 | `verify_local_source()`；测试 `test_same_look_pictures_have_different_licensable_status` |
| 封刊侧新增可核来源、可派生用途、撤销依据 | `source_ledger` / `Grant(uses, grades, formats, valid_until)` / `LicenseCatalog.revoke()`，台账随包导出 `grants_catalog.json` |
| 可被外校备课程序实际导入的素材包 | `build_school_pack()` 产出 `manifest.json + assets/`；CLI `pack`/`admit` 实跑通过 |
| 正常新学校从真实包导入一张图 | `test_normal_new_school_imports_one_picture`（含出处落盘断言） |
| 固定学校只改素材许可，导入结果改变 | `test_revoking_grant_chases_the_fixed_school`（同校同包，仅撤销 G-1001） |
| 固定可用图、换不同年级授权的学校，同版包不能绕权 | `test_other_school_cannot_reuse_pack_for_unauthorised_grade`、`test_beilin_senior_grade_uses_its_own_grant_not_yihes` |
| 三条件各自独立 | 合同/年级/版本三个独立拒绝码测试 |
| 已签课、仅一台课前能联网 | 见下节，选择“静态认证小课包”一路 |

### 已签课的离线安排：选择静态认证小课包

两条允许的路线中本实现选择**导出窄范围的已准课件**（`certified=True`）：

- 上课当天按已签授权构建只含当堂课所需素材的认证静态包，清单标注
  `certified_static` 与构建日；无网教室当天凭包内授权快照即可领用，
  `test_certified_static_pack_usable_on_class_day_only` 断言**当天可导入、
  次日整包判为过期副本**（`certified_pack_expired`），不会把旧拷贝当新授权用。
- **晚半天才补全的许可**：上午的认证包构建时台账尚无 G-1003，包内物理上不含
  该图；下午许可补全后须在联网教室按当前台账**重新领件**生成新包。上午的旧副本
  即使后来接触到新台账也不会“自动长出”那张图（`test_morning_copy_does_not_gain_the_late_picture`）。
- 联网教室的另一路（按当前目录即时领用）由 `import_pack(..., catalog=当前台账)`
  体现：撤销/过期在导入即时生效，演示脚本第 4、7 节即此路径。

一键演示：`python3 tools/school_pack_demo.py [输出目录]`；独立基线检查：
`PYTHONPATH=. python3 baseline_checks/school_pack.py`。

## 目录结构

```
reading_room/
  assets.py        地址归属分类（public / subscriber / inline）
  wire.py          wire 邮箱模型：信件、活动、通道、地图说明；校验
  supply.py        本地供图站 + 追加式请求日志（只能看见请求）
  edition.py       封存（到刊时取公共图一次、绝不取订户图）+ 本地版读写 + 替代图
  routing.py       基于已交付通道的 Dijkstra；单向、楼梯、无障碍模式
  reader.py        离线翻阅/选择/打印（文本与 HTML）
  browse.py        生成整套离线 HTML 读本（相对链接、本地图片）
  fixtures.py      确定性素材生成（含“同貌异主”图与缺失图）
  licensing.py     封刊侧：可核来源台账、授权 Grant、撤销台账、素材包构建
  school_pack.py   备课侧：合同/年级/版本三独立条件导入 + 出处留存
  school_fixtures.py 学校与授权的确定性夹具（含晚批许可）
  cli.py           import / browse / print / bases / ledger / pack / admit 入口
tools/
  demo.py              一键实况演示（写出可检查的产物）
  proof.py             纯文本证明报告
  school_pack_demo.py  外校素材包全链路演示（撤销、绕权、晚批、过期副本）
tests/
  test_reading_room.py  34 个原有测试
  test_school_pack.py   20 个素材包/授权测试
baseline_checks/
  sealed_picture.py / directed_walk.py / school_pack.py  无框架断言脚本
fixtures/      生成的 wire 邮箱 JSON（含修订地图变体）
supply_station/assets/  本地供图站文件
```

## 已知取舍

- 封存式交付假定“公共图属全期共用、到刊即可取”。若某公共图只在特定时点可用，
  封存时取不到会被记为替代图并在读本中明示（而非静默缺图）。
- 指引语料来自随信/公共图的**文字说明**（题目允许“地图及其文字说明”）；本实现
  不解析位图像素，只依据图中随附的文字描述编排路线。
- 同一期一旦封存，即为该期的稳定快照；如需新版地图，按“只换随信地图”重新封存
  一份修订版（演示中的 `issue_revised_map.json`），原信不受影响。
- 素材包授权同样以封存快照为边界：馆方只能对**实际持有且哈希可核**的本地真实
  图片签发授权；替代图（订户专属、封存时缺失）没有真实字节，任何授权都无法成立。
  静态认证课包只在认证当天有效，次日须在联网教室按当前台账重新领件；晚批许可不会
  回溯进已发出的旧包。
