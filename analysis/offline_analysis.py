# -*- coding: utf-8 -*-
"""离线分析（不依赖集群）：
A1 门控 LOFO 标定稳定性 + 阈值敏感性网格（回应 R2-3 / R1-3 / R2-8）
A2 截断 SPRT 精确 OC/ASN + 等设计错误率固定样本检验 (n*=11,k*=9) 的 OC（回应 R2-5 / R2-4）
A3 确定性面具序列相关性 P(M), P(M2|M1)（回应 R2-2）
A4 E2 墙钟分解：臂×故障均值 + 试验固定开销/边际复现成本拟合（回应 R2-9）
A5 表 D1 缺项补全：cpu_stress / net_loss_pods 的 σ²（回应 R2-8）
A6 图5 数据的中位数/IQR（回应 R2-m5）
输出：offline_results.json + 控制台报告。
"""
import json
import math
import os
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "..", "results")

def load_jsonl(name):
    with open(os.path.join(RES, name)) as f:
        return [json.loads(l) for l in f if l.strip()]

E1 = load_jsonl("exp_gate_e1.jsonl")
E1B = load_jsonl("exp_gate_e1b.jsonl")
E2 = load_jsonl("exp_gate_e2.jsonl")
CURVE = load_jsonl("exp_gate_curve.jsonl")
ALL_E1 = E1 + E1B

OUT = {}

# ---------- A1 LOFO + 阈值敏感性 ----------
# 语义真类：det_ops=确定性运维；nondet 语义类（含面具）；invalid 语义类
SEM = {"scale_zero": "det", "bad_image": "det", "bad_resource": "det",
       "net_loss90": "det_sat", "net_delay": "det_sat",     # 饱和强度→实质确定性
       "net_loss30": "weak", "net_loss60": "nondet", "net_delay4": "nondet",
       "cpu_stress": "unobs", "net_loss_pods": "nondet"}

V_R, V_D, MU, THETA = 0.05, 0.25, 0.8, 0.9

def classify(rel, disp, v_r=V_R, v_d=V_D, mu=MU, theta=THETA):
    if rel > theta * mu:
        return "invalid"
    if rel <= v_r and disp <= v_d:
        return "deterministic"
    return "nondeterministic"

rows = [(r["fault"], r["service"], r["rep"], r["rel_faulted"], r["dispersion"],
         r["gate_class"]) for r in ALL_E1]

# 阈值敏感性网格：与默认分类不一致的复现占比
sens = {}
for v_r in (0.02, 0.03, 0.05, 0.08, 0.10, 0.15):
    for v_d in (0.10, 0.15, 0.25, 0.35, 0.40):
        diff = sum(1 for f, s, i, rel, d, g in rows
                   if classify(rel, d, v_r, v_d) != classify(rel, d))
        sens["vr=%.2f,vd=%.2f" % (v_r, v_d)] = round(diff / len(rows), 4)
mu_sens = {}
for mu in (0.7, 0.75, 0.8, 0.85, 0.9):
    diff = sum(1 for f, s, i, rel, d, g in rows
               if classify(rel, d, mu=mu) != classify(rel, d))
    mu_sens["mu=%.2f" % mu] = round(diff / len(rows), 4)
OUT["A1_sensitivity"] = {"grid_vr_vd": sens, "mu": mu_sens, "n_replays": len(rows)}

# LOFO：留一故障类，用其余类按论文标定规则重推 v_r/v_d，再分类留出类
def derive_thresholds(sub):
    """标定规则的可操作化：det 语义簇（det/det_sat 且非面具歧义）rel 包络与
    nondet 语义簇 rel 下界的几何间隙中点偏保守（靠 det 侧 1/3 处）；disp 同理。"""
    det_rel = [rel for f, s, i, rel, d, g in sub
               if SEM[f] in ("det", "det_sat") and g == "deterministic"]
    nd_rel = [rel for f, s, i, rel, d, g in sub if g == "nondeterministic"]
    det_disp = [d for f, s, i, rel, d, g in sub
                if SEM[f] in ("det", "det_sat") and g == "deterministic"]
    nd_disp = [d for f, s, i, rel, d, g in sub if g == "nondeterministic"]
    if not det_rel or not nd_rel:
        return V_R, V_D
    lo_r, hi_r = max(det_rel), min(nd_rel)
    lo_d, hi_d = max(det_disp), min(nd_disp)
    v_r = lo_r + (max(hi_r - lo_r, 0)) / 3.0
    v_d = lo_d + (max(hi_d - lo_d, 0)) / 3.0
    return round(v_r + 1e-9, 4), round(v_d + 1e-9, 4)

lofo = {}
faults = sorted({f for f, *_ in rows})
for hold in faults:
    sub = [r for r in rows if r[0] != hold]
    v_r, v_d = derive_thresholds(sub)
    held = [r for r in rows if r[0] == hold]
    changed = sum(1 for f, s, i, rel, d, g in held
                  if classify(rel, d, v_r, v_d) != classify(rel, d))
    lofo[hold] = {"v_r": v_r, "v_d": v_d, "n_held": len(held),
                  "changed_vs_default": changed}
OUT["A1_lofo"] = lofo

# 全量“语义类 × 门控类”混淆表（含面具口径）
conf = defaultdict(lambda: defaultdict(int))
for f, s, i, rel, d, g in rows:
    conf[SEM[f]][g] += 1
OUT["A1_confusion_semantic"] = {k: dict(v) for k, v in conf.items()}

# ---------- A2 精确 OC/ASN ----------
P0, P1, ALPHA, BETA, KMAX, KFIX = 0.5, 0.9, 0.05, 0.10, 7, 5
NFIX, KNEED = 11, 9
lnA = math.log((1 - BETA) / ALPHA)
lnB = math.log(BETA / (1 - ALPHA))
zp = math.log(P1 / P0)
zm = math.log((1 - P1) / (1 - P0))

def sprt_exact(p, kmax=KMAX):
    """截断 SPRT 精确 OC：对(成功数,步数)状态空间做 DP。返回 (P批准, P拒绝, P弃权, E[N])。"""
    from functools import lru_cache
    @lru_cache(maxsize=None)
    def walk(llr, n):
        # 返回 (approve_prob, reject_prob, abstain_prob, expected_additional_steps)
        if llr >= lnA - 1e-12:
            return (1.0, 0.0, 0.0, 0.0)
        if llr <= lnB + 1e-12:
            return (0.0, 1.0, 0.0, 0.0)
        if n >= kmax:
            return (0.0, 0.0, 1.0, 0.0)
        a1, r1, ab1, e1 = walk(round(llr + zp, 9), n + 1)
        a0, r0, ab0, e0 = walk(round(llr + zm, 9), n + 1)
        return (p * a1 + (1 - p) * a0, p * r1 + (1 - p) * r0,
                p * ab1 + (1 - p) * ab0, 1.0 + p * e1 + (1 - p) * e0)
    return walk(0.0, 0)

def binom_ge(n, k, p):
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))

oc = {}
for p in (0.3, 0.5, 0.7, 0.9, 1.0):
    a, r, ab, en = sprt_exact(p)
    oc["%.1f" % p] = {"single": p, "majority5": round(binom_ge(KFIX, 3, p), 4),
                      "fixed11_9": round(binom_ge(NFIX, KNEED, p), 4),
                      "sprt_approve": round(a, 4), "sprt_reject": round(r, 4),
                      "sprt_abstain": round(ab, 4), "sprt_EN": round(en, 2)}
OUT["A2_exact_oc"] = {"design": {"p0": P0, "p1": P1, "alpha": ALPHA, "beta": BETA,
                                 "k_max": KMAX, "fixed_n": NFIX, "fixed_k": KNEED},
                     "oc": oc}

# ---------- A3 面具序列相关性 ----------
# E1 行序 = 执行序（fault→service→rep 连续）；对语义非确定故障统计 det(面具) 事件的
# 边缘概率与一步转移概率
mask_stats = {}
for f in ("net_loss30", "net_loss60", "net_delay4", "net_loss_pods"):
    seqs = defaultdict(list)
    for r in ALL_E1:
        if r["fault"] == f:
            seqs[r["service"]].append(r["gate_class"] == "deterministic")
    n_m = tr_mm = tr_m = 0
    tot = 0
    for s, seq in seqs.items():
        tot += len(seq)
        n_m += sum(seq)
        for a, b in zip(seq, seq[1:]):
            if a:
                tr_m += 1
                if b:
                    tr_mm += 1
    mask_stats[f] = {"n": tot, "P_mask": round(n_m / tot, 3) if tot else None,
                     "n_transitions_from_mask": tr_m,
                     "P_mask_given_mask": round(tr_mm / tr_m, 3) if tr_m else None}
OUT["A3_mask_serial"] = mask_stats

# E2 佐证：sustained 非确定故障 gated 臂中 mode 分布（confirmed=二次仍det且一致）
e2_modes = defaultdict(lambda: defaultdict(int))
for r in E2:
    if r["arm"] in ("gated_majority", "gated_sprt") and r["ftype"] in ("net_loss", "net_delay"):
        e2_modes[r["fault"]][r["mode"]] += 1
OUT["A3_e2_gated_modes"] = {k: dict(v) for k, v in e2_modes.items()}

# ---------- A4 E2 墙钟分解 ----------
NONDET = ("net_loss60", "net_delay4", "net_loss_pods")
wall = {}
for arm in ("legacy", "single_hold", "gated_majority", "gated_sprt"):
    rs = [r for r in E2 if r["arm"] == arm and r["fault"] in NONDET and r["wall_s"]]
    by_f = {}
    for f in NONDET:
        ws = [r["wall_s"] for r in rs if r["fault"] == f]
        by_f[f] = {"n": len(ws), "mean": round(sum(ws) / len(ws), 1) if ws else None}
    ws_all = [r["wall_s"] for r in rs]
    ns_all = [r.get("n_replays") or 1 for r in rs]
    # 拟合 wall ≈ F + c·n_replays（最小二乘）
    n = len(rs)
    if n > 2 and len(set(ns_all)) > 1:
        mx = sum(ns_all) / n; my = sum(ws_all) / n
        c = (sum(x * y for x, y in zip(ns_all, ws_all)) - n * mx * my) / \
            (sum(x * x for x in ns_all) - n * mx * mx)
        F = my - c * mx
        fit = {"F_per_trial": round(F, 1), "c_per_replay": round(c, 1)}
    else:
        fit = None
    wall[arm] = {"mean_wall": round(sum(ws_all) / len(ws_all), 1) if ws_all else None,
                 "mean_replays": round(sum(ns_all) / len(ns_all), 2) if ns_all else None,
                 "by_fault": by_f, "linear_fit": fit}
OUT["A4_e2_wall"] = wall

# ---------- A5 表 D1 缺项 ----------
d1 = {}
for f in ("cpu_stress", "net_loss_pods"):
    rels = [r["rel_faulted"] for r in ALL_E1 if r["fault"] == f]
    m = sum(rels) / len(rels)
    var = sum((x - m) ** 2 for x in rels) / (len(rels) - 1)
    d1[f] = {"n": len(rels), "rel_mean": round(m, 3),
             "rel_range": round(max(rels) - min(rels), 3), "sigma2": round(var, 4)}
OUT["A5_d1_fill"] = d1

# ---------- A6 图5 中位数/IQR ----------
def quart(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    med = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    q1 = xs[max(0, int(0.25 * (n - 1)))]
    q3 = xs[min(n - 1, int(0.75 * (n - 1)))]
    return {"n": n, "median": round(med, 1), "q1": round(q1, 1), "q3": round(q3, 1),
            "min": round(xs[0], 1), "max": round(xs[-1], 1)}

curve_stats = {}
for k in sorted({r["k_max"] for r in CURVE}):
    ws = [r["wall_s"] for r in CURVE if r["k_max"] == k and r["wall_s"]]
    curve_stats[str(k)] = quart(ws)
OUT["A6_curve_wall_quartiles"] = curve_stats

with open(os.path.join(HERE, "offline_results.json"), "w") as f:
    json.dump(OUT, f, ensure_ascii=False, indent=2)
print(json.dumps(OUT, ensure_ascii=False, indent=2))
