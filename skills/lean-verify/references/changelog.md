# Release history

## 2.3.0 (2026-12-13)

Add [submission checks](v2-submission.md) with one exact theorem per claim,
explicit externally confirmed premises and two isolated reviews. The strict
verifier still rejects extra axioms. Measure the compiler's projection-name
dependency convention for both declaration and expected-type inspection.

## 2.2.4 (local Source38 integration, 2026-11-05)

Join the inherited complete scoped-type and final/recheck-guard source with
Source38 compound metadata through the existing runtime, feedback, development
and exact-verifier entry points. A negotiated wire request covers at most
512 providers in serial metadata chunks of at most 128, each fully released.
Fresh Python artifact bindings, compiler resolution and final producer/epoch
checks remain mandatory; scalar16 rotation and custom transport calls remain.

Retain DiscoverImports imports `Lean.Elab.Import` and the public
`Lean.Data.Json.FromToJson`, without adding Printer or Basic. Add the two
header controls alongside the 45 inherited additional methods. Original197
cases and historical review scopes are unchanged.
The [current local integration state](https://github.com/xsoc1/rigorous-open-math-research/blob/main/plugins/lean-verify/README.md#local-source38-integration-224)
is recorded separately from the predecessor entries below.

## 2.2.0 (private Source28 source candidate, 2026-10-21)

Add explicit opt-in lean-kernel-scope-dag-v1 type output through the existing
verifier, target-list and interface-query APIs. Retain default flat pp.all and
all expected-type, full transport, closure, axiom and freshness checks. Native
per-node/fresh-root structural reconstruction is paired with independent
Python data reconstruction, complete row-text checks and mode/digest identities.
Replay preserves the recorded representation. Unknown/incomplete modes fail.
Add source for positive and refusal controls without changing old methods or
limits. This entry records an uncompiled, untested private candidate, not an
integration review, installation, release, native save or adoption.

## 2.1.2 (local correction, 2026-10-09)

Require the development entrance's output directory to be outside the project
and not its ancestor; reject every project-internal output rather than exclude
project source subtrees. Include the strict verifier's complete tool set in
loaded and common identities, including the build guard and manifest schema.
Finish status manifest/contract/stdout/job reads before final freshness checks
and bind the summary and job-output bytes across that pass. Increase supported
type-printing limits in development and strict probes and reject readable
types containing Lean's omission marker. Complete encoded expressions and
dependency bindings remain required. Original v1/v2 negative reviews and
actual reproductions remain preserved; this entry asserts no review approval,
installation, release or universal speedup.

## 2.1.1 (local correction, 2026-10-09)

Recheck trial sources and destination bytes after the potentially slow runtime
and import queries, immediately before atomic saving. Recheck every selected
manifest in one terminal pass, with common source, declared-input, runtime,
tool and listed-evidence bindings observed before and after it; recompute each
row and the combined result from that terminal pass. Durable status uses the
same stability boundary. Hash target-list bytes from the actual parsed read.
These are observed freshness checks, not an OS-wide filesystem transaction.
The first independent v1 review and actual race reproductions remain retained;
current acceptance requires new frozen evidence and a fresh correction review.

## 2.1.0 (local development, 2026-10-08)

Add an executable proof-development entrance for project/mathlib source
discovery, actual interface probes, candidate feedback, fresh atomic saving,
nonempty independent target lists and existing durable workflow jobs. Final
root checks still use the exact verifier and evidence rechecker. Extend exact
contracts with optional input-file bindings for target lists and informal
sources. Actual validation and source versions are recorded by the current
joint-development delivery; this entry does not assert installation or release.

## 2.0.1 (working tree, 2026-09-20)

Require blind formal readback and separate isolated comparison; retain exact machine evidence and partial-formalization boundaries.

Validation and publication are recorded in the round 2 correction report; a version field does not establish installation or release.

## 2.0.0

Concise, independent research guidance; reusable experience from successful and failed routes; versioned literature and annotations; current-state continuity; exact Lean target verification and reusable local feedback. Legacy immutable evidence stays readable. See the repository 2.0 implementation report for tested scope.

## Changelog (2026-08-24, v1.6.0)

- Moved release history behind this pointer, reducing the always-loaded
  `SKILL.md` from 22,944 to 19,218 bytes without changing verification gates.

## Changelog (2026-08-12)

- 新增四道闸 + 人工语义复核 (Phase 3): 编译 / sorry 扫描 / axiom 集 / 陈述守护 + 人确认形式化陈述仍忠于来源; 已批准陈述的修改需重新过审与新 guard 快照.
- 新增修复策略 (Phase 3): 陈述冻结 (修证明不动陈述签名) + sorrifier 分解 (失败块 sorry 化保留骨架, 子问题递归) + 错误分类优先 (判定 -> 分类 -> 定位 -> 修正), 最终 sorry 清零.
- 新增首错定位与错误层分类 (Phase 4): 每个发现定位第一个错误步骤并分类 (陈述/证明/依赖/边界约定); 结构化输出新增可选 first_error 字段 (schema 同步).
- 方法来源: M2F (https://github.com/optsuite/M2F), MechMath sorrifier (https://github.com/MechMath/MechMath-v1), MMAT fl-prover (https://github.com/MechMath/MechMath-agent-team), FaithSieve (https://github.com/TropicalFatFish/anonymous-faithsieve), FormalRx (https://github.com/LARK-AI-Lab/formalrx, arXiv:2607.04655).

## Changelog (2026-08-16, distilled methods round 2)
- Phase 3 机器核查升级: 单一结构化判定 gate 协议 (build_passed/sorry_axiom_hits/
  first_error 进机器可读裁决, 禁止自由文本解析当证据; 干净构建 = proved 分支,
  构建失败 = 局部反证分支, 定位首错 + 最小失败声明; 来自 forge-gates);
  原子/有界/无状态检查 (请求级临时目录 + 固定环境, 不保留会话与源码, 结果作为
  类型化值供义务图消费; 来自 jacobian lean.check).
- 修复策略新增同缺口收敛规则: 同一义务同一缺口连续三轮未修复即停止, 记录最强
  推导 + 精确缺口 (有反例则记录) 并降级裁决 (来自 dsh-rigorquant 三级停止).
- 裁决新增证伪优先规则: 任一义务被已核验反例/矛盾否决即整体否决; 状态不确定的
  义务不得当作通过, 全不确定不得 FORMALLY_VERIFIED (来自 Vibe-Mathematics).

## Changelog (2026-08-16, scaffold mode)
- 新增 Scaffold mode: 部分/结构结果必须先创建 Lean scaffold (声明 + 开放义务 +
  `-- SCAFFOLD` 头注释, 允许 `sorry`), 登记到 STATUS/README/formalization_progress,
  状态 `SCAFFOLDED`, 不得声称 FORMALLY_VERIFIED.
- 输出协议新增 `SCAFFOLDED` 状态.

## Changelog (2026-08-16, intermediate verification + supersession)
- 明确 Lean 验证也是研究途中的校验工具: 承重中间引理尽早验证, 避免走弯路.
- 更先进结果可覆盖旧结果: 旧 scaffold/partial/verified 记录标记 `superseded`
  并指向新结果, 保留历史但不得作为当前状态.

## Changelog (2026-08-16, submission audit)
- 新增 Submission audit 说明: 作为证明文件提交审计流程的一部分时, 输出必须支持
  接受决策 (FORMALLY_VERIFIED / SCAFFOLDED / REPAIRABLE_GAP / FATAL_GAP /
  VERIFICATION_INCOMPLETE), 并检查与仓库状态的一致性.

## Changelog (2026-08-16, verification tiers)
- 新增 Verification tiers: Tier 0 (scaffold skeleton) / Tier 1 (machine-checked
  lemma) / Tier 2 (full FORMALLY_VERIFIED); 使用能满足当前问题的最低档位.

## Changelog (2026-08-16, dual-track audit)
- 新增 Coexistence with informal audit: Lean 是机器轨, 不替代非正式审计; 完整交付
  要求双轨都过, 冲突按 非正式 gap > Lean 通过, Lean 失败 > 非正式通过, 论文级失败
  > 两者 裁决.

## Changelog (2026-08-16, build loop guard)
- 新增 `scripts/lake_build_guard.py` + `verify_lean_project.py` 集成: 防止会话
  反复 `lake build` / 反复 clone mathlib4 占满网络/CPU; 检查 fresh lock 与近期
  构建次数, 并提示优先 `lake exe cache get` 而非重复克隆.
- 构建鲁棒性增强: `verify_lean_project.py --build` 支持
  `--build-targets` (单文件 `lake env lean`, 不做全量 build)、`--use-cache`
  (先 `lake exe cache get`) 与 `--build-timeout`; 超时记录为失败而非成功.


## 2.2.1 - 2026-10-24

- Bound canonical development metadata sessions to 16 completed header/resolution/metadata requests before the existing close, EOF drain and restart. Preserve the same inventory deadline and complete source/artifact bindings. Custom and subclass transport behavior is preserved; strict verification remains separate.


## 2.2.2 (private Source35 correction candidate, 2026-10-24)

Restore the existing focused artifact-I/O contract of at most four contiguous
tasks per bounded resolution batch. Keep the same four-worker shared pool,
full ordered records and fresh per-file reads. Preserve Source34 canonical
metadata-session rotation and the original verifier, runtime and deadlines.
The original focused assertions reproduced 14/16 tasks; their failures and
the independent negative review remain preserved. Focused executor test
adaptation is separate from product code. This source-only candidate claims
no test, Lean, software, performance, adoption, installation or release pass.


## 2.2.3 local Source36 candidate (2026-10-25)

Compute the candidate/producer module union once for each final-forest consumer projection. The previous loop rebuilt the same set for every module. Per-source closure and provider-scope comparisons, complete artifact and source bindings, original verifier, current-code identity checks, and all action/resource limits are unchanged. Source35 actual aSeq145 final batch timed out and is retained as incomplete evidence. Source36 tests, native trial/save, exact verification, independent software review and adoption are pending; no Source35 approval is transferred.


## 2.2.4 local Source37 candidate

- Add an explicit immutable final/recheck guard bundle while retaining the production seven-argument forest adapter call.
- Recheck each Completed closure with one fresh union inventory, exact per-source inputs, irreversible callback failure and one absolute deadline.
- Keep fresh post-return and terminal-epoch source/four-part artifact checks; final completion remains a separate protocol.
- Prior unversioned author stage passed twenty synthetic and three unchanged adapter tests. This new freeze still requires full original controls, real Lean, independent software acceptance and adoption.

## Changelog (2026-09-09, DSH 2.0 adaptation)

- Short runtime notes describe skill loading and bundled paths. Research
  choices remain with the parent 2.0 guidance and the user's project.
- Background jobs and task fan-out are optional execution tools; the layer
  adds no prescribed research roles, stage sequence or quota procedure.
- Sync carries root smoke/unit tests, plugin-level helpers and v2 guides.
  Only declared layout rewrites and DSH-owned files differ from the parent.
