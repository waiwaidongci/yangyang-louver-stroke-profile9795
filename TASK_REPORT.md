# 百叶扇故障判别树 · 选树与并发续跑交付报告

> 任务口径：维修班使用百叶扇**获批的等长行程**（每单 12 帧、帧号连续、角度 0–90°）
> 与**已知故障学判别树**；台架**一单量一帧**，角度**四舍五入到整度**；
> 逐帧匹配已知样本，**存活样本只剩一种故障即定案**，**无匹配或余帧分不开即拆检**；
> 按**样本频数**算平均测量次数，并看**最慢那台**量几次；
> 选树遵循“**两项中能省一项又不增加另一项的树优先**”；
> **换树与接单并发按先后生效，已接的等回执，再用全部实测按新树排查**；
> **中断续跑不重派已接单，回读下一帧或结论**。

本交付在 `/workspace/louver_diag/` 实现了上述全部规则的**通用、可测试、可运行**内核，
用一份与 README 中 `baiyan-louver-crank-P15.csv` 同一世界观的确定性样本库
（15 条已知样本、频数合计 85、三个台架、7 类故障标签）跑通选树、并发换树与崩溃续跑，
并附 18 个 pytest 用例与全部产物。原 `backend/` 回放工程未改动；新工作流为独立包，
另附可选 FastAPI 服务（`louver_diag/api.py`）。

## 1. 结论速览

- **选定启用 `T-LEARN-AVG`（频数加权最优学习树）** 替换现行获批树 `T-APPROVED`。
- 两项指标（越小越好）：

| 树 | 策略 | 平均测量次数（频数加权） | 最慢台次数 | 最慢台 | 规则判定 |
|---|---|---:|---:|---|---|
| `T-APPROVED` | 现行获批树，帧 0→11 顺序 | **4.0706**（346/85） | **7** | RIG-1/2/3 均 7 | 基准 |
| `T-RUSH` | 邻班突击树，高频帧前置的全链 | 2.1176（180/85） | **12** | RIG-1、RIG-3 | **否决**：平均省 1.95，但最慢台 7→12（增加） |
| `T-LEARN-AVG` | 以频数加权平均最优的学习树 | **1.2235**（104/85） | **2** | RIG-1/3 | **选中**：平均 4.07→1.22（省 2.85），最慢 7→2（省 5） |
| `T-LEARN-WORST` | 以最坏情形最优的学习树 | 1.9294（164/85） | 2 | RIG-1/2/3 | 合规，但平均劣于 `T-LEARN-AVG` |

- 规则应用：`T-RUSH` 只在平均项上省钱、却把最慢台从 7 次拖到满程 12 次，
  触发“**不增加另一项**”否决；`T-LEARN-AVG` 两项同时严格改善，是唯一 Pareto 前沿，
  按题面列举顺序（先平均、后最慢）在合规候选中居首。
- 当班 5 单全部按协议闭环：3 单定案（F2/F4/F5），2 单转拆检（U-103 无匹配；U-104 为
  F6/F7 整度同形、余帧分不开）。
- 崩溃续跑核对：在 O-102 量完第 1 帧后模拟进程死亡，重开内核续跑，
  **按派单时间的帧序列与无崩溃孪生执行逐格一致**，最终结论一致；
  已接单未重派、重试接单返回同一回执（`duplicate=true`）、帧任务 `(order,frame)` 唯一。
- 真实线程并发竞赛（8 接单 + 1 换树 + 屏障同时释放）：事件 seq 连续 1..9、
  接单 10（含换树 1）、无异常；线性化顺序由提交锁决定，本论换树先于接单，协议同样正确。

## 2. 口径与实现映射

| 任务语句 | 实现位置与做法 |
|---|---|
| 角度四舍五入到整度 | `louver_diag/rounding.py`：`round_angle` 用 half-up（`floor(x+0.5)`），`2.5→3`、`11.5→12`，区别于 Python 内建银行家舍入；台架回读统一走它 |
| 等长行程、一单量一帧 | `model.FRAME_COUNT=12`；`FaultSample.frames` 为 12 个整度角；`workshop.frame_tasks` 每行是一个 `(order_id, frame)` 帧订单，`Workshop.advance_one` 一次只量一帧 |
| 匹配样本只剩一种故障就定案 | `trees.plan_action` 每步先用全部已测帧对样本库做**精确整度匹配** `match_samples`；存活样本故障标签集合恰为 1 → `diagnosed` 并提前停测 |
| 无匹配 → 拆检 | 存活集为空 → `teardown / no_matching_sample`（树的未见过读数走 `fallback` 叶，匹配判定先行） |
| 余帧分不开 → 拆检 | 树沿读数走到叶子而标签仍 ≥2，或剩余帧在匹配组内均无区分度 → `teardown / remaining_frames_inseparable` |
| 按样本频数算平均测量次数 | `trees.evaluate_tree`：`Σ freq_i·n_i / Σ freq_i`，`n_i` 为该样本在该树下的实际测量帧数 |
| 最慢那台量几次 | `max_i n_i`（最坏情形），并按 `rig` 汇总 `rig_max` 给出最慢台及其次数 |
| 省一项又不增加另一项优先 | `selection.select_tree`：候选相对现行树满足 `(平均严格降 且 最坏不增)` 或 `(最坏严格降 且 平均不增)` 才合规；多合规按 `(平均, 最坏, 树ID)` 定唯一胜者；无合规则保留现行树；另算全局 Pareto 前沿 |
| 换树与接单并发按先后生效 | `Workshop.submit_accept/submit_switch` 在同一锁与事务内分配全局连续 `seq` 并写 `events` 日志；回执含 `seq` 与树版本；`meta.active_tree` 即当前生效树 |
| 已接的等回执，再用全部实测按新树排查 | 脚本中 O-101 先以 `T-APPROVED` 量到帧 0（落盘），`SW-T-LEARN-AVG@2` 回执后，续查直接把 `{0:2°}` 喂给新树的纯函数规划；旧实测不丢弃、不重测 |
| 中断续跑不重派已接单，回读下一帧或结论 | SQLite 持久化订单/帧任务/事件；`Workshop.resume_all` 只推进未终态单；`submit_accept` 对已存在 `order_id` 幂等返回原回执；已读帧回读、悬挂派发帧补读、终态单回读结论（`advance_one(read_back=true)`） |

### 2.1 判别树如何“学”出来

- 树节点 = “下一步量哪个帧号”，分支 = 该帧整度读数的取值，叶子 = 定案/拆检。
- `build_tree(strategy=...)` 提供四种可复现构造：
  - `fixed_order`（`T-APPROVED`）：按给定帧序，只在能分裂当前匹配组的帧上落节点
    （旧 SOP 的 0→11 顺序）；
  - `full_chain`（`T-RUSH`）：按经验帧序对每一帧都建节点（含不分裂帧），
    模拟粗放全链树；
  - `optimal_avg`（`T-LEARN-AVG`）：以频数加权期望测量次数为代价做动态规划选帧，
    递归重建最优自适应树；
  - `optimal_worst`（`T-LEARN-WORST`）：以极小化最坏分支深度为目标的 DP 树。
- 排查循环与选树指标共用同一个纯函数 `plan_action(tree, samples, readings)`，
  保证“演示时的判定”和“算指标时的模拟”口径完全一致。

### 2.2 样本库设计（`data/known_faults.json`，由 `louver_diag/scenario.py` 确定性生成）

15 条样本覆盖 F1 曲柄销磨损（后段滞后）、F2 连杆卡滞（中段平台，频数最高 23）、
F3 叶片回摆（7–9 帧回落）、F4 轴套松动（前段偏大）、F5 限位偏移（末段超程），
以及刻意设置的 **F6 复位弹簧疲劳 / F7 曲柄配重松动**：两者 12 帧整度读数完全相同
（亚度差异在取整后丢失），任何角度帧都无法分开，只能拆检。各故障在锚点帧共享读数、
变体只在非锚点帧小幅扰动，使单帧通常只能缩到故障组、树的帧序选择真正影响测量次数。
当班 5 台设备的原始曲线带确定性亚度扰动，台架回读时 half-up 取整回到目标整度帧；
U-103 的新树根帧（帧 10）被注入样本库从未出现的 `0°`，构成无匹配单。

## 3. 选树核算明细（每样本测量次数）

下表为四棵树对 15 条已知样本的测量帧数（完整 JSON 见 `artifacts/tree_metrics.json`）：

| 样本 | 故障/台架/频数 | T-APPROVED | T-RUSH | T-LEARN-AVG | T-LEARN-WORST |
|---|---|---:|---:|---:|---:|
| S-F1-a | F1/RIG-1/8 | 6 | 1 | 1 | 2 |
| S-F1-b | F1/RIG-2/5 | 2 | 1 | 1 | 2 |
| S-F1-c | F1/RIG-3/3 | 2 | 1 | 1 | 2 |
| S-F2-a | F2/RIG-2/12 | 4 | 1 | 1 | 2 |
| S-F2-b | F2/RIG-1/7 | 4 | 1 | 1 | 2 |
| S-F2-c | F2/RIG-3/4 | 2 | 1 | 1 | 2 |
| S-F3-a | F3/RIG-3/6 | 5 | 1 | 1 | 2 |
| S-F3-b | F3/RIG-1/4 | 3 | 1 | 1 | 2 |
| S-F4-a | F4/RIG-1/9 | 2 | 2 | 2 | 2 |
| S-F4-b | F4/RIG-2/6 | 1 | 1 | 1 | 1 |
| S-F4-c | F4/RIG-3/3 | 2 | 4 | 2 | 2 |
| S-F5-a | F5/RIG-2/7 | 7 | 1 | 1 | 2 |
| S-F5-b | F5/RIG-1/4 | 7 | 1 | 1 | 2 |
| S-F6-nominal | F6/RIG-3/5 | 7（拆检） | 12（拆检） | 2（拆检） | 2（拆检） |
| S-F7-counter | F7/RIG-1/2 | 7（拆检） | 12（拆检） | 2（拆检） | 2（拆检） |
| **加权平均** | 权重 85 | **4.0706** | 2.1176 | **1.2235** | 1.9294 |
| **最坏/最慢台** | — | **7** | **12** | **2** | 2 |

要点：`T-RUSH` 把高频故障压到 1 帧定案，平均很漂亮，但它对 F6/F7 同形分支仍按链
走满 12 帧，使最慢台劣化到 12——正是题面规则要排除的“省一项、增另一项”。
`T-LEARN-AVG` 利用“同形组在剩余帧上无分裂可能”提前给出分不开结论（2 帧即转拆检），
并把判别帧前置，两项指标同时最优。

## 4. 并发换树与中断续跑轨迹

### 4.1 脚本化并发线性化（`artifacts/concurrency_trace.json`）

| seq | 事件 | 回执 | 生效树 | 说明 |
|---:|---|---|---|---|
| 1 | accept O-101（RIG-2/U-101） | `ACK-O-101@1` | T-APPROVED | 已接单，受理时绑定旧树版本 |
| — | O-101 按旧树推进第 1 步 | 帧 0 回读 `2°`，帧任务落盘 | T-APPROVED | “已接的”全部实测之一 |
| 2 | switch → T-LEARN-AVG | `SW-T-LEARN-AVG@2` | **T-LEARN-AVG** | 换树回执；此后排查一律用新树 |
| 3 | accept O-102（RIG-1/U-102） | `ACK-O-102@3` | T-LEARN-AVG | 换树后接单 |
| 4 | accept O-103（RIG-3/U-103） | `ACK-O-103@4` | T-LEARN-AVG | 陌生读数单 |
| 5 | accept O-104（RIG-3/U-104） | `ACK-O-104@5` | T-LEARN-AVG | F6/F7 同形单 |
| 6 | accept O-105（RIG-2/U-105） | `ACK-O-105@6` | T-LEARN-AVG | F5 单 |

崩溃注入点：O-102 在新树下量完首帧（帧 10 回读 `69°`）后，进程被关闭
（`artifacts/workshop_crash.db` 保留全部状态）。

### 4.2 续跑与孪生核对（`artifacts/resume_check.json`）

重开 `Workshop` 指向同一 SQLite：

1. 上层重试 `accept O-102` → 返回 `duplicate=true`、同一 `seq=3` 回执，**不新增事件/订单**；
2. `resume_all` 按受理顺序推进未终态单；O-102 已读的帧 10 直接回读，下一帧为帧 0
   （回读 `3°`）后匹配收敛到 F4，定案；
3. O-101 用新树消费旧树时代的帧 0 读数，再补新树根帧 10（`68°`）→ 存活样本
   S-F2-a/S-F2-b 同为 F2，定案；
4. O-103 帧 10=`0°` 无样本匹配 → 拆检；O-104 帧 10=`69°`、帧 0=`2°` 后只剩
   S-F6/S-F7 两种故障且无帧可分 → 拆检；O-105 帧 10=`74°` → F5 定案。

按帧任务自增 id 还原的**真实派单时间序**，崩溃运行与无崩溃孪生完全一致：

```
(O-101,f0) (O-102,f10) (O-101,f10) (O-102,f0) (O-103,f10)
(O-104,f10) (O-104,f0) (O-105,f10)
```

最终订单表逐项相同；5 个订单、8 个帧任务、`(order,frame)` 无重复。
另有专项测试覆盖“帧任务已派发但回读前崩溃”的悬挂行：续跑补读同一帧而不新增派单。

### 4.3 真实线程竞赛（`artifacts/threaded_race.json`）

9 个工作线程（8 个接单线程 + 1 个换树线程）经 `Barrier` 同时释放，经同一把锁提交，
主控线程只负责等待汇合。本轮线性化为 `#1 switch T-LEARN-AVG → #2..#9 accept RACE-00..07`，
seq 连续、无异常、订单数 8、换树 1。这验证并发下“先后生效”由提交顺序唯一决定，
且无论换树先到还是接单先到，状态与回执都自洽（脚本化场景则固定演示了
“接单→旧树实测→换树回执→新树续查”的关键交错）。

## 5. 代码与验证

```text
louver_diag/
  rounding.py     half-up 整度取整
  model.py        样本/设备/轨迹/结论模型与匹配规则
  trees.py        树结构、四种学习策略、plan_action 单步口径、指标核算
  selection.py    Pareto 改进选树规则
  scenario.py     确定性样本库/当班设备/陌生读数注入/数据文件生成
  workshop.py     SQLite 持久化并发工作台：幂等接单、换树日志、帧任务、崩溃续跑
  api.py          FastAPI 接口（/api/trees、/control/accept、/control/switch、
                  /orders/{id}/advance|run、/orders/{id}、/state、/resume）
  runner.py       选树→脚本并发→崩溃/续跑孪生→线程竞赛→artifacts 落盘
  cli.py          data | demo | serve
tests/            18 个 pytest 用例（取整、匹配/定案/拆检、加权指标、选树否决、
                  持久化/幂等/悬挂帧/续跑一致性、线程竞赛、HTTP 协议）
data/known_faults.json   确定性样本库与当班设备（与演示同口径）
artifacts/       tree_metrics.json、selection.json、concurrency_trace.json、
                 resume_check.json、threaded_race.json、demo_report.json、三个 SQLite 库
run_checks.sh    一键：pytest + 生成数据 + 演示
```

复现命令（环境自带 Python 3.11 与全部依赖）：

```bash
cd /workspace
/opt/solo2611/python/bin/python -m pytest tests/ -q          # 18 passed
/opt/solo2611/python/bin/python -m louver_diag.cli data    # 重生成 data/known_faults.json
/opt/solo2611/python/bin/python -m louver_diag.cli demo      # 跑全流程并刷新 artifacts/
./run_checks.sh                                              # 以上三者串联
/opt/solo2611/python/bin/python -m louver_diag.cli serve --port 18341
# 冒烟：curl http://127.0.0.1:18341/healthz ；GET /api/trees
```

已实际验证：`pytest` 18/18 通过；`cli demo` 退出码 0 且全部核对为真；
uvicorn 起服务后用 curl 完成 health→trees→accept→switch→run→state 全链路
（SMOKE-1/U-102 在 `T-LEARN-AVG` 下 2 帧定案 F4）。

## 6. 关键假设（题面未给数据表时的工程口径）

1. 题面未随附故障样本表，故按 README 的 P15 世界（12 帧等长、三台架、0–90°）
   构造了一份**确定性、带频数、含同形歧义对**的样本库作为规则的具体算例；
   引擎本身数据驱动，替换 `data/known_faults.json` 或直接传入任意 `FaultSample` 列表
   即可对真实样本重新学树、核算与选树。
2. “四舍五入到整度”按 half-up 实现（非 Python 默认银行家舍入）。
3. “余帧分不开”在实现上等价于：当前存活样本组中已不存在能分裂不同故障的未测帧；
   此时无需把 12 帧走完即转拆检（`T-RUSH` 的全链策略则刻意走满，形成最坏 12 次的对照）。
4. “最慢那台量几次”取所有样本/订单测量次数的最大值，并按 `rig` 给出最慢台；
   选树在多棵合规候选间按题面列举顺序以 `(平均, 最坏, 树ID)` 破平。
5. 并发线性化以服务端提交锁内分配的全局 seq 为准；换树对其后的排查立即生效，
   对换树前已接且已有实测的单，保留全部读数并以新树重新规划（而非重测或作废）。
