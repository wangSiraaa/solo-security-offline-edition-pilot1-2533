# 原始提交工作树核验记录

日期：2026-12-08（任务环境）

## 1. 挂工作树

原始提交为 `5e7525e3436d2b9a17392725fb3f9af42170a77c`
（`Initial task materials 2534`，主检出 `/workspace` 当时为 detached HEAD 且工作树干净）。

按题目要求，为原始提交挂一个**只读参照工作树**（新服务台代码全部写在主检出
`/workspace`，不进入该工作树，保证核验对象是未被本轮改动污染的原始材料）：

```bash
git worktree add --detach /workspace/.worktrees/original 5e7525e3436d2b9a17392725fb3f9af42170a77c
git worktree list
# /workspace                  5e7525e (detached HEAD)
# /workspace/.worktrees/original 5e7525e (detached HEAD)
```

## 2. 照附带的单向走廊例核验

附带的单向走廊例是 `baseline_checks/directed_walk.py`：它在临时目录里生成
`issue.json` 与 `issue_revised_map.json`（后者**只**把甲信随信地图的
`lobby -> west_corridor` 改为 `west_corridor -> lobby` 单向），封存修订版后
用无障碍模式签出甲信 A-101 路线，并断言：

- 路线全程无楼梯；
- 不再出现 `("lobby", "west_corridor")`；
- 出现 `("east_corridor", "venue")`（改走东廊）。

在**工作树自身的代码**上运行（显式把工作树根插到 `sys.path` 最前，打印
`reading_room.__file__` 证明确实加载工作树代码）：

```bash
PYTHONPATH=/workspace/.worktrees/original \
  python3 /workspace/.worktrees/original/baseline_checks/directed_walk.py
# => The revised one-way evidence is consumed by the offline step-free route.

PYTHONPATH=/workspace/.worktrees/original \
  python3 /workspace/.worktrees/original/baseline_checks/sealed_picture.py
# => An offline reopened edition retains the separate embedded picture and substitute.
```

## 3. 同树内 base vs 修订地图的直接对照

用工作树代码分别封存 `issue.json`（原地图：西廊坡道绕行）与
`issue_revised_map.json`（修订地图：西廊单向），对甲信 A-101 跑
`mode=step_free` 的 `reader.plan(..., basis="auto")`：

```
reading_room loaded from: /workspace/.worktrees/original/reading_room/__init__.py
BASE  step_free pairs: [('gate', 'lobby'), ('lobby', 'west_corridor'), ('west_corridor', 'venue')]
BASE  sources: ['letter_map'] stairs: False
REV   step_free pairs: [('gate', 'lobby'), ('lobby', 'east_corridor'), ('east_corridor', 'venue')]
REV   sources: ['letter_map', 'letter_text'] stairs: False
VERIFIED: the old printed west guidance changes to the east route when the in-letter map
is replaced by the one-way revision.
```

结论（对应题眼）：

1. **旧纸指引确实随信内地图改变**：同一份甲信、同一活动号、同一无障碍人群，
   地图版本从 `map_a`（西廊双向、西廊坡道入会场）换成 `map_a_revised`
   （西廊入口边改单向 `west -> lobby`）后，签出的无阶路线由
   `gate→lobby→west_corridor→venue`（纯随信地图依据）变为
   `gate→lobby→east_corridor→venue`（随信地图入口缓坡 + 随信文字东廊平层）。
2. 已经出纸的旧指引是**某个地图版本的快照**，不会随地图/现场状态自动更新；
   因此活动安全决定必须由服务台/控制台依据**当前版本化路线依据 + 现场封闭
   通知 + 当班资源**重新核算，不能取决于来客何时拿到那张纸。这正是本轮新增
   `reading_room/basis.py`（可核验路线依据）与 `service_desk/`（到场控制台）
   要解决的问题。
