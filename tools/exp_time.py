"""E_time：单次复现周期分阶段耗时插桩测量。
四臂 × 代表故障 × 2 复现，记录 注入/故障沉降/故障态探测/动作+滚动/保持沉降/动作沉降/测量/清理
各阶段耗时，解释四方案单次复现成本 c 的差异来源（测量语义、按试验固定开销摊薄），
支撑 §3.5 代价模型改写与 §4.3 的 11% 结论重新归因。
环境：REPS/SAMPLES/MAXWAIT 等同 exp_gate。输出：results/exp_time.jsonl + exp_time_summary.json。
"""
import json
import os
import sys
import time

HERE = os.path.dirname(__file__)
for p in ("eval", "harness"):
    sys.path.insert(0, os.path.join(HERE, "..", "src", p))
import opfaults                              # noqa: E402
from sli import probe_stable                 # noqa: E402
from canary_verifier import CanaryVerifier   # noqa: E402

NS = os.environ.get("CANARY_NS", "canary")
URL = os.environ.get("CANARY_URL", "http://frontend.canary.svc.cluster.local/")
REPS = int(os.environ.get("REPS", "2"))
SAMPLES = int(os.environ.get("SAMPLES", "15"))
MAXWAIT = int(os.environ.get("MAXWAIT", "60"))
RECOVER = float(os.environ.get("RECOVER", "0.9"))
FAULT_SETTLE = int(os.environ.get("FAULT_SETTLE", "10"))
ACTION_SETTLE = int(os.environ.get("ACTION_SETTLE", "15"))
SVC = os.environ.get("SVC", "productcatalogservice")
OUT = os.path.join(HERE, "..", "results", "exp_time.jsonl")
SUMMARY = os.path.join(HERE, "..", "results", "exp_time_summary.json")

# (故障名, ftype, params, 动作)
CASES = [
    ("net_loss60", "net_loss", {"rate": 60}, "restart"),
    ("net_delay4", "net_delay", {"latency": "4s", "jitter": "3s"}, "restart"),
    ("scale_zero", "scale_zero", None, "scale_up"),
]
ARMS = ["legacy", "single_hold", "gated_majority", "gated_sprt"]


def run_arm(v, arm, fault, action):
    if arm == "legacy":
        r = v.pre_validate(fault, action)
        return {"approved": bool(r["approved"]), "mode": "legacy_single",
                "n_replays": 1, "wall_s": r.get("wall_s"),
                "phase_records": [r.get("phases", {})]}
    if arm == "single_hold":
        r = v.pre_validate_single(fault, action, hold=True)
        return {"approved": bool(r["approved"]), "mode": r.get("mode"),
                "n_replays": r.get("n_replays"), "wall_s": r.get("wall_s"),
                "phase_records": [x.get("phases", {}) for x in r.get("replays", [])]}
    dec = "majority" if arm == "gated_majority" else "sprt"
    r = v.pre_validate_gated(fault, action, decision=dec)
    return {"approved": bool(r["approved"]), "mode": r.get("mode"),
            "n_replays": r.get("n_replays"), "wall_s": r.get("wall_s"),
            "phase_records": [x.get("phases", {}) for x in r.get("replays", [])]}


def main():
    base = probe_stable(URL, 12) or 1.0
    v = CanaryVerifier(NS, URL, baseline_sr=base, recover_threshold=RECOVER,
                       fault_settle_s=FAULT_SETTLE, action_settle_s=ACTION_SETTLE,
                       samples=SAMPLES, recover_max_wait=MAXWAIT)
    print("E_time base=%.3f cases=%s arms=%s reps=%d" % (base, [c[0] for c in CASES], ARMS, REPS),
          flush=True)
    fp = open(OUT, "w")
    rows = []
    for fname, ftype, params, act in CASES:
        for arm in ARMS:
            for rep in range(REPS):
                fault = {"type": ftype, "target": SVC, "params": params}
                action = {"kind": act, "target": SVC}
                t0 = time.time()
                try:
                    r = run_arm(v, arm, fault, action)
                except Exception as e:
                    try:
                        opfaults.cleanup(ftype, SVC, NS)
                    except Exception:
                        pass
                    probe_stable(URL, 8, retries=6, wait=8, threshold=0.9)
                    print(json.dumps({"fault": fname, "arm": arm, "rep": rep,
                                      "skip": str(e)[:80]}), flush=True)
                    continue
                row = {"fault": fname, "arm": arm, "rep": rep, "action": act,
                       "approved": int(r["approved"]), "mode": r["mode"],
                       "n_replays": r["n_replays"],
                       "trial_wall_s": round(time.time() - t0, 1),
                       "phase_records": r["phase_records"]}
                rows.append(row)
                fp.write(json.dumps(row, ensure_ascii=False) + "\n"); fp.flush()
                print(json.dumps({k: row[k] for k in
                                  ("fault", "arm", "rep", "n_replays", "trial_wall_s")}),
                      flush=True)
                probe_stable(URL, 8, retries=4, wait=6, threshold=0.9)
    fp.close()
    # 汇总：臂×故障 的逐阶段均值（对逐复现记录求均值）
    summ = {}
    for fname, _, _, _ in CASES:
        for arm in ARMS:
            rs = [r for r in rows if r["fault"] == fname and r["arm"] == arm]
            if not rs:
                continue
            precs = [ph for r in rs for ph in r["phase_records"] if ph]
            keys = sorted({k for ph in precs for k in ph})
            summ["%s/%s" % (fname, arm)] = {
                "n_trials": len(rs), "n_replays_total": len(precs),
                "mean_trial_wall_s": round(sum(r["trial_wall_s"] for r in rs) / len(rs), 1),
                "mean_replay_phases": {k: round(sum(ph.get(k, 0.0) for ph in precs)
                                                / len(precs), 1) for k in keys} if precs else {}}
    json.dump({"baseline": base, "rows": rows, "summary": summ},
              open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("TIME_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    print("TIME_DONE", flush=True)


if __name__ == "__main__":
    main()
