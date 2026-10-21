# -*- coding: utf-8 -*-
"""数值核对报告：读取实验结果，输出每个 ⟨…⟩ 占位符应填的数值与表格。
用法：python3 backfill_report.py（读取 ../results/）
"""
import json
import math
import os
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "..", "results")


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, c - h), 3), round(min(1.0, c + h), 3))


def load(name, jsonl=False):
    p = os.path.join(RES, name)
    if not os.path.exists(p):
        return None
    if jsonl:
        return [json.loads(l) for l in open(p) if l.strip()]
    return json.load(open(p))


print("=" * 70)
print("【SW2】E_sweep-r 真随机扫描")
sw2 = load("exp_sweep2_summary.json")
if sw2:
    print("  fixed_test_design:", sw2["fixed_test_design"])
    total_rep = 0
    for p, rec in sorted(sw2["summary"].items()):
        total_rep += rec["n_manifested"] + rec["n_invalid"]
        print("  p=%s p̂=%.3f CI%s inval=%d | iid: runs_z=%.2f runs_p=%.3f lag1=%.3f"
              % (p, rec["p_hat"], rec["p_hat_CI95"], rec["n_invalid"],
                 rec["iid_checks"]["runs_z"], rec["iid_checks"]["runs_p"],
                 rec["iid_checks"]["lag1_autocorr"]))
        for rule in ("sprt", "majority5", "fixed_test"):
            rv = rec["real_verdicts"][rule]
            print("     %-10s verdicts=%d approve=%d rate=%s CI=%s abstain=%d mean_n=%s"
                  % (rule, rv["n_verdicts"], rv["n_approve"], rv["approve_rate"],
                     rv["approve_CI95"], rv["n_abstain"], rv["mean_n"]))
    print("  ⟨SW2:n⟩ =", total_rep)
else:
    print("  (pending)")

print("=" * 70)
print("【E6】端到端")
e6 = load("exp_e6_summary.json")
e6r = load("exp_e6.jsonl", jsonl=True)
if e6 and e6r:
    for k, rec in sorted(e6["summary"].items()):
        print("  %s: n=%d approve=%d rate=%s CI=%s abstain=%d modes=%s first_gate=%s replays=%s wall=%s"
              % (k, rec["n"], rec["n_approve"], rec["approve_rate"], rec["approve_CI95"],
                 rec["n_abstain"], rec["modes"], rec["first_gate"],
                 rec["mean_replays"], rec["mean_wall_s"]))
    # 按路由条件分解（p=0.5 的 sprt 臂：首个有效复现 nondet=路由进SPRT vs det=面具快路径）
    for arm in ("sprt", "sprtp"):
        rows = [r for r in e6r if r["arm"] == arm and r["p"] == 0.5]
        routed = [r for r in rows if any(x["gate"] == "nondeterministic"
                                         for x in r["replays"][:1])]
        masked = [r for r in rows if r["replays"] and r["replays"][0]["gate"] == "deterministic"]
        seqd = [r for r in rows if str(r["mode"]).startswith("sequential")]
        fap = lambda rs: (sum(r["approved"] for r in rs), len(rs))
        print("  [%s p=0.5] 首复现nondet: FA=%d/%d %s | 首复现det(面具): FA=%d/%d %s | 最终走序贯: FA=%d/%d"
              % (arm, *fap(routed), wilson(*fap(routed)), *fap(masked), wilson(*fap(masked)),
                 *fap(seqd)))
    n_trials = len(e6r)
    print("  ⟨E6:n⟩ =", n_trials)
else:
    print("  (pending)")

print("=" * 70)
print("【CAL】留出集")
for tag in ("a", "b"):
    cal = load("exp_cal_%s_summary.json" % tag)
    if cal:
        print("  cal_%s:" % tag)
        for f, s in cal["summary"].items():
            print("    %-14s %s rel_mean=%.3f disp_mean=%.2f" %
                  (f, s["gate_classes"], s["rel_mean"], s["disp_mean"]))
    else:
        print("  cal_%s (pending)" % tag)
ca = load("exp_cal_a.jsonl", jsonl=True) or []
cb = load("exp_cal_b.jsonl", jsonl=True) or []
if ca or cb:
    print("  ⟨CAL:n⟩ =", len(ca) + len(cb))

print("=" * 70)
print("【E2B】覆盖侧扩充 (net_loss 40/80 pods)")
e2b = load("exp_gate_e2b_summary.json")
if e2b:
    for arm, s in e2b["summary"].items():
        print("  %-16s FA=%s/%s FR=%s/%s abstain=%s replays=%s wall=%s"
              % (arm, s["false_approve"], s["n_bad_actions"],
                 s["false_reject_strict"], s["n_good_actions"],
                 s["abstain"], s["mean_replays"], s["mean_wall_s"]))
    # 合并 E2 原覆盖侧（8 可靠/臂）
    e2 = load("exp_gate_e2.jsonl", jsonl=True)
    e2b_rows = load("exp_gate_e2b.jsonl", jsonl=True)
    for arm in ("legacy", "single_hold", "gated_majority", "gated_sprt"):
        old = [r for r in e2 if r["arm"] == arm and r["y_true"] == 1]
        new = [r for r in e2b_rows if r["arm"] == arm and r["y_true"] == 1]
        fr_o = sum(1 for r in old if r["approved"] == 0)
        fr_n = sum(1 for r in new if r["approved"] == 0)
        k, n = fr_o + fr_n, len(old) + len(new)
        print("  合并FR %-16s %d/%d %s (旧 %d/%d + 新 %d/%d)"
              % (arm, k, n, wilson(k, n), fr_o, len(old), fr_n, len(new)))
else:
    print("  (pending)")

print("=" * 70)
print("【TIME】分阶段耗时")
tm = load("exp_time_summary.json")
if tm:
    for k, s in sorted(tm["summary"].items()):
        print("  %-28s trial=%ss phases=%s" % (k, s["mean_trial_wall_s"],
                                               s["mean_replay_phases"]))
else:
    print("  (pending)")

print("=" * 70)
n_e2b = len(load("exp_gate_e2b.jsonl", jsonl=True) or [])
n_e6 = len(load("exp_e6.jsonl", jsonl=True) or [])
print("【TOTAL:trials】= 272 + %d(E2B) + %d(E6) = %d" % (n_e2b, n_e6, 272 + n_e2b + n_e6))
