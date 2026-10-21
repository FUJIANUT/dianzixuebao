# 基于确定性门控与序贯判定的微服务修复前置验证方法 —— 实验代码、注入配置与原始判定轨迹

Pre-Execution Validation of Microservice Remediation via Determinism Gating and Sequential Testing — code, fault-injection configurations, raw verdict trajectories and analysis scripts.

本仓库是论文《基于确定性门控与序贯判定的微服务修复前置验证方法》（姜春茂，叶儒祎，陈理文；《电子学报》，2026 年录用，稿件编号 C260763）的配套开源材料，按论文 4.1 节“协议披露”的承诺公开：实验代码、Chaos Mesh 注入配置、全部原始判定轨迹（逐复现门控类别、SLI 读数、判定路径、分阶段耗时）与时延数据、分析脚本。仓库只包含复现论文所必需的内容。

## 目录结构

| 路径 | 内容 |
|---|---|
| `src/harness/gate.py` | 确定性门控：由故障态探针码流计算相对强度 rel、窗口离散度 disp，三分类（invalid / deterministic / nondeterministic） |
| `src/harness/sprt.py` | 截断 Wald 序贯概率比检验（SPRT）内核与固定次数多数表决 |
| `src/harness/canary_verifier.py` | 前置验证器：基线臂①单发（best-of 测量）、臂②单发+注入保持+稳态测量、臂③④门控+多数表决/门控+截断 SPRT（算法 1），含“注入物在位确认”路由扩展与分阶段耗时记录 |
| `src/harness/opfaults.py` | 故障注入与清理：确定性运维故障（kubectl）与 Chaos Mesh 持续注入故障（NetworkChaos / StressChaos 模板内嵌于代码，参数见论文表 C1）、注入保持 `reassert()`、真值表 |
| `src/harness/sli.py` | SLI 探测（集群内 prober 逐次码流）、best-of 恢复测量与稳态测量 |
| `src/harness/actions.py` | 修复动作（重启/回滚/扩容）与真随机 Bernoulli 间歇失效执行器 `flaky_restart(p)` |
| `tools/exp_gate.py` | 主实验：`MODE=e1` 门控标定/留出集纯复现测量，`MODE=e2` 四方案主对比与覆盖侧扩充矩阵，`MODE=curve` 保真度—代价曲线 |
| `tools/exp_sweep2.py` | 受控规则验证（RQ4）：真随机可靠度流上的真实序贯判定，含等设计错误率固定样本检验设计、游程检验与 lag-1 自相关 |
| `tools/exp_e6.py` | 端到端试验（RQ5）：非确定性故障 + 间歇失效动作，三臂，顺序随机化 |
| `tools/exp_time.py` | 单次复现周期分阶段耗时插桩（表 C4） |
| `tools/run_revision_chain*.sh` | 实验链脚本（含各实验的环境变量、种子与健康门禁），即论文所用协议 |
| `infra/setup_testbed.sh` | 测试床搭建：kind 集群 + Online Boutique（canary 命名空间）+ 放宽就绪探针/关闭负载发生器 + prober + Chaos Mesh v2.7.2 |
| `results/` | 原始判定轨迹与汇总（见下表），**论文全部数字均由这些文件计算** |
| `analysis/offline_analysis.py` | 离线分析：阈值敏感性、留一故障类标定、四规则解析工作特性（表 4）、固定样本检验设计等 |
| `analysis/backfill_report.py` | 由结果文件重算论文中各实验的统计量（表 2/3/5/6、表 C4、表 D2 等） |
| `tests/` | 离线单元测试（无需集群） |

## 结果文件与论文对应关系

| 文件 | 试验/复现数 | 论文位置 | 说明 |
|---|---|---|---|
| `exp_gate_e1.jsonl`, `exp_gate_e1b.jsonl` | 90 + 10 次纯复现 | 4.2 节、图 3、表 D1 | 门控标定集（10 类故障 × 2 服务 × 5 次） |
| `exp_gate_e2.jsonl` | 272 次试验 | 4.3 节、表 2、表 3、图 4 | 四方案主对比矩阵（执行顺序 = 行序） |
| `exp_gate_curve.jsonl` | 40 次试验 | 4.4 节、图 5 | 截断上限 k_max ∈ {1,2,3,5,7} 扫描 |
| `exp_gate_e2b.jsonl` | 32 次试验 | 4.3 节 | 覆盖侧扩充矩阵（钉死丢包 40%/80%，测量窗 120 s） |
| `exp_cal_a.jsonl`, `exp_cal_b.jsonl` | 40 + 30 次纯复现 | 附录 D.3、表 D2 | 阈值冻结的留出集（含未参与标定的 cartservice） |
| `exp_sweep2.jsonl` | 200 次复现 | 4.5 节、表 5、图 6 | 真随机 Bernoulli 可靠度流（SEED=20260819） |
| `exp_e6.jsonl` | 48 次试验 | 4.6 节、表 6 | 端到端三臂（SEED=20260820，顺序随机化），含逐复现轨迹 |
| `exp_time.jsonl` | 24 次试验 | 表 C4 | 分阶段耗时插桩 |
| `exp_cases.jsonl` | 6 条 | 4.7 节 | 案例剖析所用的完整判定轨迹捕获 |

每个 `*.jsonl` 对应一个 `*_summary.json`（脚本运行结束时自动汇总）。主要字段：

- 纯复现记录（e1/e1b/cal）：`fault, service, rep, sli_faulted, rel_faulted, dispersion, window_rates, gate_class, wall_s`。
- 验证试验记录（e2/e2b/curve）：`arm, fault, service, action, y_true`（真值：1 可靠 / 0 不可靠）`, verdict, approved, n_replays, n_invalid, predicted_success, sigma2_faulted, wall_s`（`curve` 另含 `k_max`）。
- 受控规则验证（sweep2）：逐次复现 `p, i, did_fix`（掷币结果）`, X`（恢复判定）`, sli_faulted, sli_after, gate, manifested, wall_s`；汇总文件含各档 p̂、三规则真实序贯判定、游程检验与固定样本检验设计 (n*, k*)。
- 端到端（e6）：`arm`（single / sprt / sprtp）`, p, y_true, verdict, approved, n_replays, replays`（逐复现门控类别、读数与判定路径）`, sprt, did_fix_seq, wall_s`。
- 耗时插桩（time）：`arm, fault, action, phase_records`（逐复现各阶段耗时）`, trial_wall_s`。

## 快速开始（无需集群）

```bash
python3 -m pytest tests -q                 # 离线单测：SPRT 边界/错误率、门控三分类、固定样本设计、游程检验等
cd analysis
python3 offline_analysis.py                # 阈值敏感性、留一标定、解析工作特性（输出 offline_results.json）
python3 backfill_report.py                 # 由 results/ 重算论文各表统计量
```

## 复现实验（需要测试床）

1. 搭建测试床：`bash infra/setup_testbed.sh`（docker + kind + kubectl；默认 1 控制面 + 5 工作节点，`WORKERS` 可改）。论文的生产/金丝雀同构对照见表 C2，生产命名空间 `default` 可按同法再部署一套。
2. 运行实验（在 `tools/` 下，参数通过环境变量传入，默认值与论文一致，见各脚本文档字符串）：

```bash
cd tools
MODE=e1 REPS=5 python3 exp_gate.py                    # 门控标定（RQ1）
MODE=e2 REPS=2 python3 exp_gate.py                    # 四方案主对比（RQ2）
MODE=curve KSWEEP=1,2,3,5,7 python3 exp_gate.py       # 保真度—代价曲线（RQ3）
bash run_revision_chain2.sh                           # 覆盖侧扩充 → 留出集 → 受控规则验证 → 端到端（RQ4/RQ5）
REPS=2 python3 exp_time.py                            # 分阶段耗时插桩
```

实验环境：Kubernetes（kind v1.34.0）、Online Boutique v0.10.5（11 个服务，负载发生器 0 副本，就绪探针放宽至 15 s 周期/6 次失败阈值）、Chaos Mesh v2.7.2、集群内 prober（`curlimages/curl`）。单次完整实验链耗时以小时计，`results/` 已提供全部原始数据。

## 引用

姜春茂, 叶儒祎, 陈理文. 基于确定性门控与序贯判定的微服务修复前置验证方法[J]. 电子学报, 2026（录用待刊）.

Jiang Chunmao, Ye Ruyi, Chen Liwen. Pre-execution validation of microservice remediation via determinism gating and sequential testing[J]. Acta Electronica Sinica, 2026 (accepted). (in Chinese)

## 许可证

本仓库以 MIT 许可证发布（见 `LICENSE`）。用于学术研究或结果复现时请引用上述论文。
