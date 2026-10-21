"""主实验：非确定性故障下的修复前置验证（确定性门控+序贯判定）。
三模式（MODE 环境变量）：
  e1     现象测量（RQ1）：各故障类型只注入不施动作，测故障态 SLI 的窗口离散度与跨复现方差，
         验证"门控统计量可区分确定性/非确定性故障"，并为 v_th 标定提供数据。
  e2     主对比（RQ2）：4 臂 × (故障,动作) × REPS——
         ①legacy 单发原版(best-of,无保持) ②single_hold 单发+注入保持
         ③gated_majority 门控+固定k多数 ④gated_sprt 门控+SPRT（本文）
         真值=GT_FIX 构造表（gray 组合剔除）；报告 误批/误拒/弃权/复现次数/墙钟 + Wilson CI。
  curve  保真度—代价曲线（RQ3）：非确定性故障上扫 K_MAX∈{1,2,3,5,7}，错误率 vs 验证时延。
环境：CANARY_NS/CANARY_URL/SERVICES/REPS/FAULTS/ARMS/K_MAX/K_FIXED/P0/P1/ALPHA/BETA/
     FAULT_SETTLE/ACTION_SETTLE/SAMPLES/MAXWAIT/RECOVER/OUT/SUMMARY。
输出：results/exp_gate_<mode>.jsonl + exp_gate_<mode>_summary.json；进度打印逐行 JSON。
"""
import json
import math
import os
import sys
import time

HERE = os.path.dirname(__file__)
for p in ("eval", "harness"):
    sys.path.insert(0, os.path.join(HERE, "..", "src", p))
import gate as gatemod                       # noqa: E402
import opfaults                              # noqa: E402
from sli import probe_incluster, probe_stable  # noqa: E402
from canary_verifier import CanaryVerifier   # noqa: E402

MODE = os.environ.get("MODE", "e1")
CANARY_NS = os.environ.get("CANARY_NS", "canary")
CANARY_URL = os.environ.get("CANARY_URL", "http://frontend.canary.svc.cluster.local/")
SERVICES = os.environ.get("SERVICES", "productcatalogservice,currencyservice").split(",")
REPS = int(os.environ.get("REPS", "3"))
FAULT_SETTLE = int(os.environ.get("FAULT_SETTLE", "10"))
ACTION_SETTLE = int(os.environ.get("ACTION_SETTLE", "15"))
SAMPLES = int(os.environ.get("SAMPLES", "15"))
MAXWAIT = int(os.environ.get("MAXWAIT", "60"))
RECOVER = float(os.environ.get("RECOVER", "0.9"))
K_MAX = int(os.environ.get("K_MAX", "7"))
K_FIXED = int(os.environ.get("K_FIXED", "5"))
P0 = float(os.environ.get("P0", "0.5"))
P1 = float(os.environ.get("P1", "0.9"))
ALPHA = float(os.environ.get("ALPHA", "0.05"))
BETA = float(os.environ.get("BETA", "0.10"))
OUT = os.environ.get("OUT", os.path.join(HERE, "..", "results", "exp_gate_%s.jsonl" % MODE))
SUMMARY = os.environ.get("SUMMARY",
                         os.path.join(HERE, "..", "results", "exp_gate_%s_summary.json" % MODE))

# 故障谱：name -> (type, params)。E1 含丢包梯度；E2 取代表集（env FAULTS 可覆盖）。
FAULT_SPECS = {
    "scale_zero": ("scale_zero", None),
    "bad_image": ("bad_image", None),
    "bad_resource": ("bad_resource", None),
    "net_loss30": ("net_loss", {"rate": 30}),
    "net_loss60": ("net_loss", {"rate": 60}),
    "net_loss90": ("net_loss", {"rate": 90}),
    # 延迟作用于每包,成功需 2*delay+0.7s<8s 即单包<3.65s:
    # 8s±5s→P(成功)≈0.06 确定性全灭(E1 实测 rel≤0.09); 4s±3s→P≈0.33 非确定性带(E2 用)
    "net_delay": ("net_delay", {"latency": "8s", "jitter": "5s"}),
    "net_delay4": ("net_delay", {"latency": "4s", "jitter": "3s"}),
    "cpu_stress": ("cpu_stress", {"workers": 4, "load": 100}),
    "net_loss_pods": ("net_loss_pods", {"rate": 60}),
    # 新增：钉死实例丢包的两个新强度档（40%=弱显现区、80%=面具高发区），扩充覆盖侧可靠动作样本。
    # 注：延迟版钉死故障(net_delay_pods)在本测试床不可用——旧 Pod 死亡时被延迟的 TCP 连接无 RST，
    # 入口 gRPC 长连接黏死至重传超时(~15min)，SLI 测量被污染（冒烟实测，见论文 §5 讨论）。
    "net_loss40_pods": ("net_loss_pods", {"rate": 40}),
    "net_loss80_pods": ("net_loss_pods", {"rate": 80}),
    "net_delay4_pods": ("net_delay_pods", {"latency": "4s", "jitter": "3s"}),
}
DEFAULT_FAULTS = {
    "e1": "scale_zero,bad_image,bad_resource,net_loss30,net_loss60,net_loss90,net_delay,cpu_stress,net_loss_pods",
    "e2": "scale_zero,bad_image,bad_resource,net_loss60,net_delay4,net_loss_pods",
    "curve": "net_loss60,net_delay4,net_loss_pods",
}
FAULTS = os.environ.get("FAULTS", DEFAULT_FAULTS[MODE]).split(",")
ARMS = os.environ.get("ARMS", "legacy,single_hold,gated_majority,gated_sprt").split(",")
ACTIONS = os.environ.get("ACTIONS", "restart,rollback,scale_up").split(",")


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    center = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, center - half), 3), round(min(1.0, center + half), 3))


def emit(fp, row):
    fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    fp.flush()
    print(json.dumps(row, ensure_ascii=False), flush=True)


def make_verifier(base):
    return CanaryVerifier(CANARY_NS, CANARY_URL, baseline_sr=base, recover_threshold=RECOVER,
                          fault_settle_s=FAULT_SETTLE, action_settle_s=ACTION_SETTLE,
                          samples=SAMPLES, recover_max_wait=MAXWAIT)


def run_arm(v, arm, fault, action, k_max=None):
    """统一四臂调用，返回标准化 verdict dict。"""
    if arm == "legacy":
        r = v.pre_validate(fault, action)
        return {"verdict": "approved" if r["approved"] else "rejected",
                "approved": bool(r["approved"]), "mode": "legacy_single",
                "predicted_success": r["predicted_success"], "n_replays": 1,
                "n_invalid": 0, "wall_s": None, "sigma2_faulted": None}
    if arm == "single_hold":
        return v.pre_validate_single(fault, action, hold=True)
    if arm == "gated_majority":
        return v.pre_validate_gated(fault, action, decision="majority",
                                    k_max=k_max or K_MAX, k_fixed=K_FIXED,
                                    p0=P0, p1=P1, alpha=ALPHA, beta=BETA)
    if arm == "gated_sprt":
        return v.pre_validate_gated(fault, action, decision="sprt",
                                    k_max=k_max or K_MAX, k_fixed=K_FIXED,
                                    p0=P0, p1=P1, alpha=ALPHA, beta=BETA)
    raise ValueError("unknown arm: " + arm)


# ---------------- E1 现象测量：只注入不施动作 ----------------

def mode_e1():
    base = probe_stable(CANARY_URL, 12) or 1.0
    print("E1 baseline=%.3f faults=%s services=%s reps=%d" % (base, FAULTS, SERVICES, REPS),
          flush=True)
    rows = []
    fp = open(OUT, "w")
    for fname in FAULTS:
        ftype, params = FAULT_SPECS[fname]
        for svc in SERVICES:
            for rep in range(REPS):
                t0 = time.time()
                token = opfaults.induce(ftype, svc, CANARY_NS, params)
                time.sleep(FAULT_SETTLE)
                pf = probe_incluster(CANARY_URL, SAMPLES)
                g = gatemod.decide(pf["success_rate"], pf.get("codes", []), base,
                                   recover_threshold=RECOVER)
                opfaults.cleanup(ftype, svc, CANARY_NS, token)
                # 等待回到基线再进下一轮，避免串扰
                probe_stable(CANARY_URL, 8, retries=4, wait=6, threshold=0.9)
                row = {"fault": fname, "ftype": ftype, "service": svc, "rep": rep,
                       "sli_faulted": round(pf["success_rate"], 3),
                       "rel_faulted": g["rel_faulted"], "dispersion": g["dispersion"],
                       "gate_class": g["class"], "window_rates": g["window_rates"],
                       "wall_s": round(time.time() - t0, 1)}
                rows.append(row)
                emit(fp, row)
    fp.close()
    summ = {}
    for fname in FAULTS:
        rs = [r for r in rows if r["fault"] == fname]
        if not rs:
            continue
        rels = [r["rel_faulted"] for r in rs]
        summ[fname] = {
            "n": len(rs), "rel_mean": round(sum(rels) / len(rels), 3),
            "rel_range": round(max(rels) - min(rels), 3),
            "sigma2_across": round(gatemod.variance(rels), 4),
            "disp_mean": round(sum(r["dispersion"] for r in rs) / len(rs), 3),
            "gate_classes": {c: sum(1 for r in rs if r["gate_class"] == c)
                             for c in ("deterministic", "nondeterministic", "invalid")}}
    print("E1_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    json.dump({"baseline": base, "rows": rows, "summary": summ},
              open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("E1_DONE")


# ---------------- E2 主对比：四臂 × (故障,动作) ----------------

def gt_label(fname, act):
    """构造真值：1=该动作真修复；0=不修复；None=gray(部分修复)剔除。"""
    ftype = FAULT_SPECS[fname][0]
    gt = opfaults.GT_FIX[ftype]
    if act in gt["gray"]:
        return None
    return 1 if act in gt["fix"] else 0


def mode_e2():
    base = probe_stable(CANARY_URL, 12) or 1.0
    print("E2 baseline=%.3f arms=%s faults=%s reps=%d" % (base, ARMS, FAULTS, REPS), flush=True)
    v = make_verifier(base)
    rows = []
    fp = open(OUT, "w")
    for fname in FAULTS:
        ftype, params = FAULT_SPECS[fname]
        fault_tmpl = {"type": ftype, "params": params}
        for svc in SERVICES:
            for act in ACTIONS:
                yt = gt_label(fname, act)
                if yt is None:
                    continue
                for rep in range(REPS):
                    for arm in ARMS:
                        fault = dict(fault_tmpl, target=svc)
                        action = {"kind": act, "target": svc}
                        t0 = time.time()
                        r = run_arm(v, arm, fault, action)
                        row = {"fault": fname, "ftype": ftype, "service": svc,
                               "action": act, "rep": rep, "arm": arm, "y_true": yt,
                               "verdict": r["verdict"], "approved": int(r["approved"]),
                               "mode": r.get("mode"),
                               "predicted_success": r.get("predicted_success"),
                               "n_replays": r.get("n_replays"),
                               "n_invalid": r.get("n_invalid"),
                               "sigma2_faulted": r.get("sigma2_faulted"),
                               "wall_s": r.get("wall_s") or round(time.time() - t0, 1)}
                        rows.append(row)
                        emit(fp, row)
    fp.close()
    summ = {}
    for arm in ARMS:
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        fa = sum(1 for r in rs if r["y_true"] == 0 and r["approved"] == 1)   # 误批准
        n0 = sum(1 for r in rs if r["y_true"] == 0)
        fr = sum(1 for r in rs if r["y_true"] == 1 and r["approved"] == 0)   # 误拒绝(含弃权,严格口径)
        n1 = sum(1 for r in rs if r["y_true"] == 1)
        ab = sum(1 for r in rs if str(r["verdict"]).startswith("abstain"))
        walls = [r["wall_s"] for r in rs if r["wall_s"]]
        reps_used = [r["n_replays"] for r in rs if r.get("n_replays")]
        summ[arm] = {"n": len(rs),
                     "false_approve": fa, "n_bad_actions": n0,
                     "fa_rate": round(fa / n0, 3) if n0 else None,
                     "fa_CI95": list(wilson(fa, n0)) if n0 else None,
                     "false_reject_strict": fr, "n_good_actions": n1,
                     "fr_rate": round(fr / n1, 3) if n1 else None,
                     "fr_CI95": list(wilson(fr, n1)) if n1 else None,
                     "abstain": ab, "abstain_rate": round(ab / len(rs), 3),
                     "mean_replays": round(sum(reps_used) / len(reps_used), 2) if reps_used else None,
                     "mean_wall_s": round(sum(walls) / len(walls), 1) if walls else None}
    print("E2_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    json.dump({"baseline": base, "config": {"arms": ARMS, "faults": FAULTS, "reps": REPS,
                                            "k_max": K_MAX, "k_fixed": K_FIXED,
                                            "p0": P0, "p1": P1, "alpha": ALPHA, "beta": BETA},
               "rows": rows, "summary": summ},
              open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("E2_DONE")


# ---------------- E3 曲线：K_MAX 扫描（保真度—代价） ----------------

def mode_curve():
    base = probe_stable(CANARY_URL, 12) or 1.0
    kvals = [int(x) for x in os.environ.get("KSWEEP", "1,2,3,5,7").split(",")]
    print("CURVE baseline=%.3f ks=%s faults=%s" % (base, kvals, FAULTS), flush=True)
    v = make_verifier(base)
    rows = []
    fp = open(OUT, "w")
    for k in kvals:
        for fname in FAULTS:
            ftype, params = FAULT_SPECS[fname]
            for svc in SERVICES:
                for act in ACTIONS:
                    yt = gt_label(fname, act)
                    if yt is None:
                        continue
                    for rep in range(REPS):
                        fault = {"type": ftype, "params": params, "target": svc}
                        action = {"kind": act, "target": svc}
                        r = v.pre_validate_gated(fault, action, decision="sprt", k_max=k,
                                                 p0=P0, p1=P1, alpha=ALPHA, beta=BETA)
                        row = {"k_max": k, "fault": fname, "service": svc, "action": act,
                               "rep": rep, "y_true": yt, "verdict": r["verdict"],
                               "approved": int(r["approved"]), "n_replays": r["n_replays"],
                               "wall_s": r["wall_s"]}
                        rows.append(row)
                        emit(fp, row)
    fp.close()
    summ = {}
    for k in kvals:
        rs = [r for r in rows if r["k_max"] == k]
        if not rs:
            continue
        fa = sum(1 for r in rs if r["y_true"] == 0 and r["approved"] == 1)
        n0 = sum(1 for r in rs if r["y_true"] == 0)
        fr = sum(1 for r in rs if r["y_true"] == 1 and r["approved"] == 0)
        n1 = sum(1 for r in rs if r["y_true"] == 1)
        ab = sum(1 for r in rs if str(r["verdict"]).startswith("abstain"))
        walls = [r["wall_s"] for r in rs if r["wall_s"]]
        summ[str(k)] = {"n": len(rs), "fa": fa, "n0": n0, "fr": fr, "n1": n1,
                        "abstain_rate": round(ab / len(rs), 3),
                        "mean_wall_s": round(sum(walls) / len(walls), 1) if walls else None}
    print("CURVE_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    json.dump({"baseline": base, "rows": rows, "summary": summ},
              open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("CURVE_DONE")


if __name__ == "__main__":
    {"e1": mode_e1, "e2": mode_e2, "curve": mode_curve}[MODE]()
