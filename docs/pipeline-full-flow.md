# 数学研究工作流 · 从问题到可核查的结果

先判断用户委托了什么. 开题需要查清哪些工作已经存在; 接续要找到真正改变
结论的下一步. 不要求每次调用所有组件.

```mermaid
flowchart TD
    B{"本次委托"}
    B -->|一次性问题| C["直接回答或按要求调研"]
    B -->|新项目| D["选定独立目录"]
    D -->|短开题| E["查原文与缺口"]
    D -->|长期调研| H1["先建仓再分批调研"]
    E -->|一次建仓写入| F["首页 · 地图 · 接续"]
    H1 --> F
    F -->|只开题| G["交付证据与下一步"]
    B -->|已有项目| H["核对进度与未决任务"]
    H --> I["选取关键数学步骤"]
    F -->|继续研究| I
    I --> J["推导 · 反例 · 计算 · Lean"]
    J -->|仍有可检验的缺口| I
    J -->|简短答复| G
    J -->|交接或成稿| M["选取原题、论证与证据"]
    M --> N["简报 · 正文 · 地图 · 复现"]
    N -->|交研究稿| G
    N -->|正式提交| P["每项结论对应 Lean 定理 · 列出引用公理"]
    P --> Q["盲读声明 · 另人核对引用与整稿"]
    Q -->|全部通过| R["封装已核验版本"]
    R --> G
    Q -->|缺项或退回| L
    J -->|申请核验或修复| K["精确核验与独立复核"]
    K -->|通过| G
    K -->|退回| L["隔离 · 查依赖 · 修订"]
    L --> I
```

### 新项目: 先调研再求解

按[开题指引](../skills/math-research-workflow/references/project-start.md)
选定独立目录, 从提示词提取题目和精确问题. 短开题由模型先读材料, 再用
`start_project.py` 一次创建本地 Git 仓库和相互链接的入口. 长调研先建仓以便随时续接.
脚本只记录实际提供的内容, 不负责检索或证明.

从中英文开放检索、原始文献列表、公开代码项目、专业社群与独立线索找候选.
先对照最接近的原文和反例或勘误, 再投入昂贵验证. 明确来源、假设、差距、访问
限制与下一步. 若原文已回答问题, 给出对照; 只委托开题时到此停止.

### 已有项目: 在原入口接续

从当前进度和相关证明出发. [续接工具](../skills/math-research-workflow/references/v2-continuity.md)
可帮助核对作业与输入, 未知结果先查证再重试. 不重建仓库, 不默认重新做全域调研.
[首页与研究地图](../skills/math-research-workflow/references/project-pages.md)
分别回答“最强结论是什么”和“它依赖什么”. 图与文字同步, 原文与人的批注保留.

### 选路与协作: 先判断缺哪一步

例如, 已有证明对每个参数给出一个截断点, 目标却是对所有参数一致的尾估计.
先试一个随参数移到任意高频的尖峰. 若它满足已有估计却破坏一致性, 就知道
重算更多固定参数不能补上缺口. 再查原问题的结构能否排除它, 或直接估计一致尾和.
这区分了[估计不够强与原命题错误](../skills/rigorous-open-math-research/references/v2-research-experience.md).

题名搜不到时, 按障碍查[已有步骤](../skills/manage-math-research-program/references/task-context.md#find-a-step-in-another-subject).
例如用 `reuse --query "uniform tail"` 取至多三条线索. 若只命中“缺一致尾界”,
这是尚待解决的问题, 不是可引用的尾界. 查原文的量词、常数依赖和证明位置后再选用.
有价值的中间步骤只留[一条批注](../skills/manage-math-research-program/references/v2-library.md#save-the-move-not-a-second-paper-summary):
遇到什么障碍、如何处理、原文位置. 第二个问题实际使用或需独立引用时再建卡.
新出处补注原版本; 推广另述条件和证明, 地图按实际使用的命题连边.

一条紧密相连的证明直接做. [需要分工时](../skills/math-research-workflow/references/collaboration.md),
由有权限和工具的协调者分出可独立交付的部分. 例如自己推一般公式, 请计算者只返回
小规模全枚举、覆盖数和取等样例. 收到后对照公式, 用不符的样例定位遗漏的边界情形.
不能派发时说明限制, 自行计算不等于独立核验. 只委托评估时不启动作业.

### 交付: 让没读过对话的人接着做

简短更新只需说明结论的变化、依据和剩余缺口. 需要[独立交接](../skills/math-research-workflow/references/delivery.md)
时, 从现有项目选出原题、相关结果及实际依赖, 复用原有证明文件.
提供给读者的简报说明最强结论、核心思想、路线障碍和需要判断的数学问题.
正文给出独立可检查的论证, 地图把结论连回证据与复现材料.
不把计算当证明, 不把方法失效写成原命题为假.

如有值得带走的步骤, 在对应事实上选填 `reuse`. 首页和简报展示用法、适用边界、
正文位置及已有应用或重开条件. 例如[直接截断为什么失败](../skills/math-research-workflow/assets/handoff/brief.json)
与[平移后如何补救](../skills/math-research-workflow/assets/handoff/solved.json).
只作启发的反例用 `related`, 真正依赖的引理用 `needs`. 不额外派发或要求逐条填表.

只在交付时[生成材料](../skills/math-research-workflow/references/delivery-format.md).
已有地图和首页按需链接到成品, 不复制全库或覆盖旧交付. 交研究稿可以有明确缺口;
申请正式验收时, 重查成稿对原题的覆盖与引理之间新写的连接.

### 正式提交: 每项结果都能查回 Lean

[逐项核验并封装](../skills/lean-verify/references/v2-submission.md).
正文、引理、反例和有限计算的数学断言均须有对应的 Lean 定理. 能调用库证明就调用;
仅当引用结果已有可核对的外部确认, 且检索项目与相关外部库未找到可用证明时,
才可陈述为具名公理. 地图单列每项的实际引用公理, 不能用公理填自己的缺口.

先派新代理盲读编译后的声明, 再派另一位逐项核对原题、引用原文、查库证据和整稿覆盖.
缺审、漏项或版本不符, 只交研究稿. 通过后以 `seal` 生成的目录为准, 首页列出各定理
依赖的引用公理. 依赖外部前提与严格闭合分开报告. 封装不自动提交 Git 或发布.

### 研究和接收: 按用途选择证据

- [知识复用](../skills/manage-math-research-program/references/task-context.md): 命中只是线索, 回到实际条件与证据.
- [Lean 开发](../skills/lean-verify/references/v2-development.md): 可在推导中使用. 局部编译、精确根、独立语义验收分别报告.
- [独立核验与纠错](../skills/math-research-workflow/references/v2-verification-loop.md): 冻结最小材料, 新上下文复核. 修复后重查受影响项, 不把所有依赖自动判错.
- 交付区分证明、条件归约、数值证据和猜想. 只有写入正式接收知识才走相应接收器. 提交、远端发布和对外发送均受实际授权限制.

<details>
<summary>历史 1.x 全流程: 仅用于旧封存任务与兼容检查</summary>

> Historical 1.x protocol reference. Its fixed phases, roles and record requirements
> apply only when explicitly operating that legacy protocol. For ordinary 2.0
> research use the current SKILL.md and v2 guides. Immutable old evidence is unchanged.

## Pipeline full flow: from a math problem to a verified result

This document describes one full run of the math-research workflow pipeline
(`$math-research-workflow` driving `manage-math-research-program` →
`rigorous-open-math-research` → `lean-verify` → submission audit), including
all major branches and terminal states.

## Overview

At literature retrieval, use the management skill's
[library runtime](../skills/manage-math-research-program/references/library-runtime.md):
query cached versions, capture actual retrieved bytes, read bounded passages,
write scoped tool cards and candidate annotations, then regenerate pointers.
Only selected current cards enter a task packet, with applicability rechecked.

At quota or session recovery, use workflow `scripts/recovery_status.py inspect`
and `prepare-resume`. Inspect the latest verified lineage, reconcile in-flight
workers and successor drafts, and continue from canonical receipt pointers.
Persist material results before expensive work because a hard cutoff cannot
save retrospectively. See the
[recovery protocol](../skills/math-research-workflow/references/quota-interruption-recovery.md).
For DSH installation diagnostics use repository `scripts/dsh-doctor.py`;
resolve the loaded skill path before executing helpers.

```mermaid
flowchart LR
  A["输入数学问题"] --> S1["Stage A 任务准备<br/>manage-math-research-program"]
  S1 --> S2["Stage B 求解<br/>closure-first + 按 decision_delta 有界派发"]
  S2 --> S3["Stage C 验证<br/>lean-verify + 双轨审计"]
  S3 --> S4["提交审计 8e<br/>manage"]
  S4 --> Z["结果汇报 / 入库"]
```

## Full flow with branches

```mermaid
flowchart TD
  IN["输入数学问题"]
  IN --> A1["初始化/恢复项目<br/>(project.json, state/RESUME.md)"]
  A1 --> A1B{"存在 blueprint-project.json?"}
  A1B -->|"是"| A1C["active plugin blueprintctl ensure 一次<br/>后续 canonical 操作只走 gateway"]
  A1B -->|"否, legacy"| A2
  A1C --> A2["写任务包 task packet<br/>+ 可选 theorem.lean 骨架 + budget"]
  A2 --> A3["B0 新颖性前置门禁<br/>(openness + novelty + 文献快照)"]
  A3 -->|"问题已解决"| E0["停止/报告已解决"]
  A3 -->|"与已有结果矛盾"| E1["报告冲突/拒绝"]
  A3 -->|"通过"| B0["Stage B: 读问题, 建定理契约"]

  B0 --> B1["紧凑预扫描<br/>research_map + tools + 最新 handoff"]
  B1 --> B2["closure-first gate<br/>定位首个 open load-bearing obligation"]
  B2 --> B3["coordinator direct attempt<br/>+ cheapest falsification probe"]
  B3 -->|"FALSIFIED"| E2["该声明被否证<br/>REFUTED / COUNTEREXAMPLE"]
  B3 -->|"CLOSED"| B4{"全部 root obligations<br/>是否 CLOSED?"}
  B4 -->|"否"| B2
  B3 -->|"OPEN_EXACT_GAP"| B5{"是否存在可改变决策的<br/>decision_delta?"}
  B5 -->|"否"| BP["严格部分结果 / 精确缺口<br/>停止或 handoff"]
  B5 -->|"是"| B6["有界 Worker / 子 agent<br/>只领取明确 obligation"]
  B6 -->|"有效 decision_delta"| B2
  B6 -->|"空白/重复/no-delta"| BP

  B4 -->|"是"| F0["写 completion_manifest.json<br/>绑定 canonical obligation_graph.json + contract/proof/dependencies"]
  F0 --> V1["fresh independent package audit<br/>写 completion_audit.json"]
  V1 -->|"non-PASS"| V1x["只回灌精确 gaps"] --> B2
  V1 -->|"PASS + gaps=[]"| FC["Fast-close STOP<br/>禁止后续 Stage B 研究模型调用"]
  FC --> FU{"是否有单次 frontier 授权?"}
  FU -->|"无"| C0
  FU -->|"有"| FUR["frontier_upgrade.json<br/>sequence=1 + 绑定证书 + 正整数预算 + stop condition"]
  FUR --> FUC["执行一次有界 frontier call<br/>root proof 保持冻结"] --> C0

  B3 -.->|"预算检查（每步边界）"| BK
  B6 -.->|"预算检查"| BK
  BK["预算检查"]
  BK -->|"足够"| B2
  BK -->|"接近完成但不够"| B9["request_extension（请求追加）"]
  BK -->|"耗尽/即将触发限额"| Q0["冻结新派发; 合并已返回原子工件<br/>登记 unresolved in-flight work"]
  Q0 --> Q1["写 interruption_state-NN.json<br/>completed/open/do-not-repeat + cumulative metrics"]
  Q1 --> Q2["checkpoint_resume.py seal<br/>写不可变 interruption_checkpoint-NN.json"]
  Q2 --> B10["PAUSED_BUDGET: handoff 绑定 state/checkpoint<br/>封存后不再做研究模型调用"]
  B10 --> R0["额度恢复: verify checkpoint<br/>必须在首个模型调用之前"]
  R0 -->|"STALE"| RX["确定性核对变化<br/>写新的 numbered state/checkpoint"] --> R0
  R0 -->|"READY"| R1["写 immutable resume_receipt-NN.json<br/>只读 minimal_read_set"]
  R1 --> RA["advance next segment draft<br/>版本化 whiteboard/closure, 原 checkpoint 不变"]
  RA -->|"有未决 worker"| R2["RECONCILE_INFLIGHT<br/>禁止先开新 worker"] --> B2
  RA -->|"无未决 worker"| B2

  C0["Stage C: 执行任务包中的 formalization decision"]
  C0 --> C2["① Lean scaffold (Tier 0) 锁陈述"]
  C2 --> C3["② Lean 完整验证 (Tier 2, 完成标签)"]
  C3 -->|"通过"| C4["③ statement fidelity + 论文级再验证"]
  C3 -->|"失败"| C3x["修 Lean (statement freeze / sorrifier)"] --> C2
  C4 -->|"通过"| D0["提交审计 8e"]
  C4 -->|"证明层失败"| C4x["回 Stage B 修自然语言证明"] --> B2
  C4 -->|"形式化层失败"| C3x

  D0["仓库比对"]
  D0 -->|"重复"| E3["REJECT"]
  D0 -->|"矛盾"| E4["停止，先解决矛盾"]
  D0 -->|"干净"| D1["依规则加入:<br/>更新STATUS/index/papers/tools + superseded + commit/push"]
  D1 --> Z["结果汇报 / 入库"]
```

## Branch summary

| 位置 | 分支 | 结果 |
| --- | --- | --- |
| Blueprint runtime | marker 存在 / legacy 无 marker | active gateway ensure 一次 / 保持现有 layout, 不隐式迁移 |
| B0 新颖性 | 已解决 / 矛盾 / 通过 | 停止 / 拒绝 / 继续 |
| closure-first | FALSIFIED / CLOSED / OPEN_EXACT_GAP | 否证 / 下一个 root / 精确缺口 |
| spawn gate | 有 decision_delta / 无 decision_delta | 有界派发 / 部分结果或 handoff |
| completion audit | PASS 且零缺口 / non-PASS | STOP / 仅回灌精确 gaps |
| STOP 后 | 无授权 / 单次有效授权 | 结束 Stage B / 一次有界 frontier call |
| 预算 | 够 / 追加 / 耗尽 | 继续 / 请求追加 / 封存 state+checkpoint 后 PAUSED_BUDGET |
| 恢复门禁 | READY / STALE | 最小读取并执行 first_action / 确定性核对后重封存 |
| Lean 验证 | 通过 / 失败 | 形式化通过 / 修 Lean 或回 NL |
| 论文级验证 | 通过 / 失败 | 交付 / 修论文 |
| 8e 比对 | 重复 / 矛盾 / 干净 | REJECT / 停止 / 入库 |

## Blueprint v2.2 active runtime gateway

When `blueprint-project.json` exists, it is the physical-layout authority.
Resolve the active `manage-math-research-program` plugin from the loaded skill
path, then run exactly one binding preflight after installation or update:

```text
py -3 <active-manage-plugin>/runtime/blueprintctl.py ensure \
  --project <project-root>
```

The binding records only disposable runtime state under the declared work
root and binds project identity/root plus the active runtime-code hash. It
fails closed on schema or runtime drift, path escape, and disagreement
between the layout and configured artifact root. Canonical operations then use
the same entry point:

```text
py -3 <active-manage-plugin>/runtime/blueprintctl.py validate --project <project-root>
py -3 <active-manage-plugin>/runtime/blueprintctl.py query --project <project-root> snapshot
py -3 <active-manage-plugin>/runtime/blueprintctl.py validate-submission --project <project-root> --submission submissions/<id>
py -3 <active-manage-plugin>/runtime/blueprintctl.py integrate --project <project-root> --submission submissions/<id>
```

The gateway executes plugin-owned deterministic code. Project-local Blueprint
Python tools must not be executed or copied. Relative evidence locators resolve
from the configured artifact root, so a canonical graph under `blueprint/` can
bind artifacts under `research/` without false broken-path reports. Projects
without a marker remain on their documented legacy layout until an explicit,
receipt-backed migration is authorized.

## Whole-project and scoped validation

The default gate validates the complete logical project rooted at `--project`:

```text
python validate_pipeline.py --project <project-root>
```

When a new experiment is intentionally isolated inside a repository that has
unrelated historical migration debt, validate the nested logical project from
the physical repository root:

```text
python validate_pipeline.py --project <repository-root> \
  --scope <relative-logical-root>
```

The scoped root must contain `project.json` or `blueprint-project.json`.
Discovery starts from that root and every source, task-packet, formalization,
checkpoint, and completion-certificate binding remains inside it. Absolute or
escaping paths, markerless roots, and nested git repositories fail before the
gate can return success. With `--check-git`, only changes under the selected
scope are considered.

The output always labels the result `scoped` and states that artifacts outside
the logical root were not assessed. Therefore, a scoped PASS can certify one
new experiment without claiming that legacy whole-project problems are fixed;
the unscoped command remains the only whole-project verdict.

## Cross-root Tier 0 scaffold handoff

A scoped Stage B run can create a valid scaffold inside its own logical root,
while the canonical Stage C Lean project lives elsewhere in the same physical
repository. A scoped gate cannot validate the external copy without breaking
scope confinement. After copying the scaffold and updating the destination
registration indexes, seal a separate physical-repository receipt:

```text
python formalization_handoff.py seal \
  --project <physical-repository-root> \
  --handoff-id FH-<stable-id> \
  --source-root <relative-source-logical-root> \
  --source-manifest <path-within-source-root> \
  --source-proof <path-within-source-root> \
  --destination-root <relative-destination-logical-root> \
  --destination-artifact <path-within-destination-root> \
  --registration "<destination-index>::<durable-anchor>" \
  --output research/formalization-handoffs/FH-<stable-id>.json
```

Before Stage C consumes the destination copy:

```text
python formalization_handoff.py verify \
  --project <physical-repository-root> \
  --handoff research/formalization-handoffs/FH-<stable-id>.json
```

Only `READY` permits consumption. The v1 receipt supports only
`formalization=scaffold` with `copy_mode=exact`: source and destination Lean
files must have identical hashes. It binds both project markers and IDs, the
source run manifest/proof/scaffold, the destination scaffold, and durable
registration anchors. The output is immutable. It is not a Lean verification
verdict and cannot promote a scaffold to `FORMALLY_VERIFIED`.

Immediately after `READY`, record consumption before Stage C changes the copy:

```text
python formalization_handoff.py consume \
  --project <physical-repository-root> \
  --handoff research/formalization-handoffs/FH-<stable-id>.json \
  --stage-c-registration "<registered-index>::<exact-receipt-anchor>"
```

The output is the canonical immutable sibling
`research/formalization-handoffs/FHC-<stable-id>.json`. A second consumption,
an unbound registration, or a caller-selected output path is not allowed.
Consumption explicitly leaves mathematical and verification status unchanged.

Replay the consumption history with:

```text
python formalization_handoff.py verify-consumption \
  --project <physical-repository-root> \
  --consumption research/formalization-handoffs/FHC-<stable-id>.json
```

`CONSUMED_READY` permits legitimate later evolution of the destination
scaffold, while continuing to bind the immutable receipt, source package,
consumer project identity, consumption-time scaffold hash, and durable Stage C
registration. Receipt/source drift, anchor removal, duplicate consumption, or
any mathematical or verification promotion fails closed.

## Fast-close certificate

`closure_gate.md` 只保存人类可读摘要与两个 hash binding. `STOP` 的确定性依据在:

- `completion_manifest.json`: 绑定 contract, canonical `obligation_graph.json`,
  candidate proof, dependencies, author 与 freeze timestamp. Manifest 的 root
  array 必须与 graph 完全相等, 每个 proof anchor 必须真实存在于冻结证明中.
- `completion_audit.json`: 由不同 reviewer 生成, 绑定 completion manifest hash,
  且必须满足 `review_type=fresh_independent_package`, `verdict=PASS`,
  `load_bearing_gaps=[]`, review time 不早于 freeze time.
- 可选 `frontier_upgrade.json`: 不改变 `STOP`, 只能 `sequence=1`, 必须绑定上面两个
  证书, 以 path/hash/locator 绑定用户请求或 pre-existing frontier, 并给出正整数
  预算与精确停止条件. 同一 base manifest/audit pair 只能出现一次.

`validate_pipeline.py` 会复算全部文件 hash, 验证 root closure, reviewer independence,
timestamps 与 frontier budget. 2026-08-29 起, 具有标准日期 run ID 的 Stage B run
若存在 `research_ledger.md` 但没有 `closure_gate.md`, 门禁失败. 旧 run 不追溯改写.

## Quota interruption certificate

Quota recovery uses a separate certificate boundary and does not change a
mathematical verdict:

- `interruption_state-NN.json` is the semantic snapshot: contract/whiteboard/
  closure bindings, completed and open obligations, exact gaps, unresolved
  workers, do-not-repeat actions, current status, first resume action, minimal
  read set, bounded budget, and stop condition.
- `interruption_checkpoint-NN.json` is an immutable deterministic envelope over
  the state and every referenced artifact. Re-sealing is byte-idempotent; a
  changed state receives a new segment number.
- `resume_receipt-NN.json` can be written only after `verify` returns `READY`.
  It freezes the first action and read set. `STALE` forbids a model call until
  deterministic reconciliation produces a new checkpoint.
- `checkpoint_resume.py advance` verifies the predecessor checkpoint/receipt,
  copies mutable whiteboard and closure bindings to the next numbered paths,
  and writes `interruption_state-(NN+1).json` with `advance_draft=true`.
  The draft cannot seal until its semantic delta is finalized and the flag is
  removed. This prevents an edit from invalidating an earlier checkpoint.
- Before sealing the draft, the numbered whiteboard and closure gate must meet
  the current schemas. At validation time, `validate_pipeline.py` verifies the
  latest sealed checkpoint and validates exactly the whiteboard and closure
  paths selected by its state. Sequence-00 and other predecessor records stay
  immutable and are not treated as current. If the latest checkpoint is
  `STALE`, validation fails without falling back to an ancestor.
- Segment `00` is the trust root. Every later state binds the immediately
  previous checkpoint and its unique canonical receipt. The gate rejects a
  broken sequence, duplicate receipt path, resume time before seal, lost
  completed/do-not-repeat item, transcript injection, or unreviewed status
  change. A typed `REFINES` or `SUPERSEDES` record may rename a predecessor
  obligation while automatically retiring its old action. The receipt is
  derived from the verified in-memory state snapshot;
  status-upgrade evidence and audit must be distinct and content-hash fresh
  across the full lineage.
- For benchmarks, the state binds arm/task/workspace, prompt, harness, source
  snapshot, hidden-gold state, segment index, and cumulative wall/response/
  tool/token/cost counters. Counters are finite and non-decreasing. Resume never resets counters or silently mixes an
  infrastructure-replacement run. Local checkpoint overhead is separate and
  unscored unless preregistration says otherwise.

Live regression on 2026-08-31 used the BVE KP-DET scoped run. The v1.14.0 gate
misread immutable sequence-00 records and reported 11 format problems. The
checkpoint-current selector then correctly exposed 12 schema defects in the
actual sequence-02 records. A deterministic `advance` created and sealed
compliant sequence-03 records without changing sequences 00-02; the final
scoped gate reported 0 hard problems and 1 expected partial-status warning.
This is a scoped validation result, not a whole-project PASS.

After sealing, the interrupted segment makes no further research-model call.
Unresolved child sessions are the first resume action; completed obligations,
completed arms, audits, and audited-failed routes are not repeated because the
quota reset. The detailed protocol is
`skills/math-research-workflow/references/quota-interruption-recovery.md`.

## Terminal states

- `Fast-close decision: STOP` — Stage B 已由结构化证书闭合; 仅允许确定性边界操作,
  任务包已预先要求的 Stage C, 或一次单独授权的 bounded frontier call.
- `FORMALLY_VERIFIED_PROOF` — 完整 + 机器验证
- `INDEPENDENTLY_AUDITED_PROOF` — 独立审计通过
- `CANDIDATE_COMPLETE_PROOF` — 候选完整证明
- `RIGOROUS_PARTIAL_RESULT` — 严格部分结果
- `COUNTEREXAMPLE_CANDIDATE` / `REFUTED` — 反例/否证
- `PAUSED_BUDGET` — 预算暂停，可恢复
- `NO_MATERIAL_PROGRESS` — 无实质进展
- `BLOCKED` / `INTERRUPTED`（带 handoff）— 阻塞/中断，可续接

## Research map

Throughout the run, every route/method, intermediate result, unexpected
finding, failure reason, tool, open direction, and human/other-agent
contribution is continuously collected into the project's `research_map.md`
(see `manage-math-research-program` workflow 8f).

## Real-time recording of routes and tools (method library)

Recording is **real-time, not deferred to the end**. At every material step:

- A route/attempt is opened → record it in `research_map.md` `## 2. Routes and
  methods tried` (route / who / status / evidence).
- A method or tool is invented/discovered → register it in `tools/` (or
  `knowledge/tools/`) **and** add a pointer in the research map `## 5. Tools and
  method library`, with provenance (producing run, inputs, environment, hash).
- An intermediate result / surprise appears → record in `research_map.md`
  `## 3. Intermediate results and unexpected findings`.
- A failure happens → record in `## 4. Failed attempts and failure reasons`
  and add the dead end to `## 7. Avoid list`.
- A human or another agent contributes a route → merge into `## 8. Human /
  other-agent contributions` as a lead to verify.

The workflow can use `scripts/update_research_map.py` (`--route`, `--finding`,
`--failure`, `--avoid`, `--human`) for these appends, or update the map
directly. This ensures partial progress and every created tool are captured
immediately, so later agents/humans can reuse them and do not rediscover or
re-optimize an already-explored route.

## Text/tree version of the full flow

```text
输入数学问题
   │
   ▼
Stage A · 任务准备 (manage-math-research-program)
   ├─ 初始化/恢复项目 (project.json, state/RESUME.md)
   ├─ 若有 blueprint-project.json: active blueprintctl ensure 一次
   │    └─ 后续 canonical validate/query/submit/integrate 只走 plugin gateway
   ├─ 写任务包 task packet
   │    └─ 可选: theorem.lean 骨架 (带 sorry) + budget 块
   └─ B0 新颖性前置门禁 (openness + novelty + 文献快照)
        ├─ 问题已解决 ────────→ 停止 / 报告已解决
        ├─ 与已有结果矛盾 ────→ 报告冲突 / 拒绝
        └─ 通过 ─────────────→ 进入 Stage B
   │
   ▼
Stage B · 求解 (rigorous-open-math-research; closure-first, 有条件子 agent)
   ├─ 读问题 → 建定理契约 / obligation graph
   ├─ [实时记录] 新路线/新工具出现 → 立即写入 research_map + tools/ 方法库
   ├─ 紧凑预扫描: research_map / tools / LEMMA_INDEX / 最新 handoff
   ├─ closure-first: 定位首个 open load-bearing obligation
   ├─ coordinator direct attempt + cheapest falsification probe
   │    ├─ FALSIFIED → REFUTED / COUNTEREXAMPLE
   │    ├─ CLOSED → 继续下一个 root obligation
   │    └─ OPEN_EXACT_GAP
   │         ├─ 无 decision_delta → 严格部分结果 / handoff
   │         └─ 有 decision_delta → 有界 Worker / 子 agent
   │              ├─ 有效增量 → 合并后回到 closure-first
   │              └─ 空白/重复/no-delta → 不再购买全局审计, 停止或 handoff
   ├─ 预算检查 (每步边界)
   │    ├─ 足够 → 继续
   │    ├─ 接近完成但不够 → request_extension (请求追加)
   │    └─ 耗尽/即将触发限额
   │         ├─ 冻结新派发, 合并已返回的原子工件
   │         ├─ 写 numbered interruption_state (义务/in-flight/do-not-repeat/metrics)
   │         ├─ seal immutable checkpoint, handoff 绑定两者
   │         └─ PAUSED_BUDGET; 封存后不再做研究模型调用
   │              └─ 额度恢复
   │                   ├─ verify=STALE → 确定性核对, 新编号重封存
   │                   └─ verify=READY → 写 resume receipt, 只读 minimal set
   │                        └─ advance next draft, 版本化 whiteboard/closure
   │                             ├─ 有未决 worker → 先 RECONCILE_INFLIGHT
   │                             └─ 无未决 worker → 执行精确 first_action
   └─ 全部 root obligations CLOSED
        ├─ 写 canonical obligation_graph.json
        ├─ 写 completion_manifest.json 并冻结 hashes/root anchors
        ├─ fresh independent reviewer 写 completion_audit.json
        ├─ non-PASS → 只回灌精确 gaps
        └─ PASS + load_bearing_gaps=[] → Fast-close STOP
             ├─ 不再启动 Stage B 研究模型调用
             ├─ 只完成确定性 boundary records
             └─ 可选一次 frontier_upgrade.json 授权调用
                  ├─ sequence=1 + 原证书 hash bindings
                  ├─ user request / pre-existing frontier 引用
                  └─ 正整数预算 + 精确 stop condition
   │
   ▼ (Stage B STOP; root proof 已冻结)
执行任务包中已记录的 formalization decision
   │
   ▼
Stage C · 验证 (lean-verify + 双轨审计)
   ├─ ① Lean scaffold (Tier 0) → 锁陈述、搭骨架
   │    └─ [实时记录] scaffold 登记到 STATUS / formalization_progress
   ├─ ② Lean 完整验证 (Tier 2)
   │    ├─ 通过
   │    └─ 失败 → 修 Lean (statement freeze / sorrifier)
   │         └─ 若证明本身有缺陷 → 回自然语言证明
   ├─ ③ statement fidelity + 论文级再验证 (如有 paper)
   │    ├─ 整篇 correct → 交付
   │    └─ 失败 → 修论文，不静默跳过
   │
   ▼
提交审计 8e
   ├─ 仓库比对
   │    ├─ 与现有结果重复 → REJECT
   │    ├─ 与现有结果矛盾 → 停止，先解决矛盾
   │    └─ 干净 → 继续
   ├─ (先查反例库: 已被反例/失败阻塞 → 拒绝或转修订)
   └─ 依规则加入
        ├─ 更新 STATUS / README / formalization_progress / research_map
        ├─ 更新 index / state / RESUME
        ├─ 正式验证 → papers/ LaTeX (8c)
        ├─ 新工具 → tools/ 带溯源 (已在过程中实时登记)
        ├─ 旧结果被覆盖 → 标 superseded
        └─ commit + push (origin → fork)
   │
   ▼
结果汇报 / 入库
```

All possible terminal states:

```text
Fast-close decision: STOP (Stage B certificate boundary)
FORMALLY_VERIFIED_PROOF / INDEPENDENTLY_AUDITED_PROOF
CANDIDATE_COMPLETE_PROOF        RIGOROUS_PARTIAL_RESULT
COUNTEREXAMPLE_CANDIDATE/REFUTED  PAUSED_BUDGET (可恢复)
NO_MATERIAL_PROGRESS             BLOCKED / INTERRUPTED (带 handoff)
```

</details>
