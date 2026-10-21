"""E6：端到端验证——非确定性故障 + 中等可靠度
（真随机 Bernoulli）修复动作，完整走 pre_validate_gated 部署路径（门控自然路由，不越过）。

场景：net_loss_pods（60% 丢包钉死到注入时刻实例）+ flaky_restart(p)（以真 Bernoulli(p) 概率
真正执行 restart 换 Pod=真修复，否则空操作=修复脚本未生效）。E1 实测该故障单次复现约半数
"确定性面具"、半数非确定——端到端试验因此同时测得：
  (a) 被门控判非确定→路由进 SPRT 的分支上 α̃ 收益的直接实证；
  (b) 面具→非持续快路径分支上 FA≈p 的路由边界实测（4.5 节声明的边界，此处量化）；
  (c) 路由扩展"注入物在位确认"（confirm_pinned_det，意见1(iii)）能否堵住 (b) 的快路径漏洞。

三臂：
  single  臂②单发+稳态测量（对照，预期批准率≈p̂）
  sprt    臂④门控+SPRT（正文算法 1 原规则：仅持续注入型确定性分类需二次确认）
  sprtp   臂④+路由扩展：注入物在位（sustained ∪ pinned）确定性分类均需二次确认

真值：p=0.5（=p0，不可靠）任何批准=误批准；p=0.9（=p1，可靠）未批准=严格口径误拒绝。
试验顺序全局随机化（显式种子）。测量一律稳态语义（settled_always，见 §3.3）。
环境：SPEC="0.5:sprt:12,0.5:sprtp:12,0.5:single:6,0.9:sprt:8,0.9:sprtp:8,0.9:single:4"、
SVC/RATE/SAMPLES/RECOVER/FAULT_SETTLE/ACTION_SETTLE/READY_WAIT/SEED/WATCHDOG。
输出：results/exp_e6.jsonl + exp_e6_summary.json（含逐复现轨迹与分阶段耗时）。
"""
import json
import math
import os
import random
import signal
import sys

HERE = os.path.dirname(__file__)
for p in ("eval", "harness"):
    sys.path.insert(0, os.path.join(HERE, "..", "src", p))
import actions                                  # noqa: E402
import opfaults                                 # noqa: E402
from sli import probe_stable                    # noqa: E402
from canary_verifier import CanaryVerifier      # noqa: E402

NS = os.environ.get("CANARY_NS", "canary")
URL = os.environ.get("CANARY_URL", "http://frontend.canary.svc.cluster.local/")
SVC = os.environ.get("SVC", "productcatalogservice")
RATE = int(os.environ.get("RATE", "60"))
SPEC = os.environ.get("SPEC",
                      "0.5:sprt:12,0.5:sprtp:12,0.5:single:6,0.9:sprt:8,0.9:sprtp:8,0.9:single:4")
SAMPLES = int(os.environ.get("SAMPLES", "12"))
RECOVER = float(os.environ.get("RECOVER", "0.9"))
FAULT_SETTLE = int(os.environ.get("FAULT_SETTLE", "10"))
ACTION_SETTLE = int(os.environ.get("ACTION_SETTLE", "20"))   # 稳态测量沉降(吸收 gRPC 重连尾)
READY_WAIT = int(os.environ.get("READY_WAIT", "90"))
SEED = int(os.environ.get("SEED", "20260820"))
WATCHDOG = int(os.environ.get("WATCHDOG", "2400"))           # 单试验看门狗
P0, P1, ALPHA, BETA = 0.5, 0.9, 0.05, 0.10
KMAX = int(os.environ.get("K_MAX", "7"))
OUT = os.path.join(HERE, "..", "results", "exp_e6.jsonl")
SUMMARY = os.path.join(HERE, "..", "results", "exp_e6_summary.json")
ALPHA_TILDE = ALPHA / (1 - BETA)


class _TO(Exception):
    pass


def _alarm(s, f):
    raise _TO()


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, c - h), 3), round(min(1.0, c + h), 3))


def slim_replays(replays):
    """逐复现轨迹（瘦身版入 jsonl）。"""
    out = []
    for r in replays or []:
        out.append({"gate": (r.get("gate") or {}).get("class"),
                    "rel": (r.get("gate") or {}).get("rel_faulted"),
                    "disp": (r.get("gate") or {}).get("dispersion"),
                    "X": int(bool(r.get("recovered"))),
                    "sli_faulted": r.get("sli_faulted"), "sli_after": r.get("sli_after"),
                    "pinned": r.get("pinned"), "wall_s": r.get("wall_s"),
                    "phases": r.get("phases")})
    return out


def run_trial(v, arm, p):
    fault = {"type": "net_loss_pods", "target": SVC, "params": {"rate": RATE}}
    action = {"kind": "flaky_restart", "target": SVC, "params": {"p": p}}
    n_flaky0 = len(actions.FLAKY_LOG)
    if arm == "single":
        r = v.pre_validate_single(fault, action, hold=True)
    elif arm == "sprt":
        r = v.pre_validate_gated(fault, action, decision="sprt", k_max=KMAX,
                                 p0=P0, p1=P1, alpha=ALPHA, beta=BETA)
    elif arm == "sprtp":
        r = v.pre_validate_gated(fault, action, decision="sprt", k_max=KMAX,
                                 p0=P0, p1=P1, alpha=ALPHA, beta=BETA,
                                 confirm_pinned_det=True)
    else:
        raise ValueError(arm)
    did = [e["did_fix"] for e in actions.FLAKY_LOG[n_flaky0:]]
    return r, did


def main():
    random.seed(SEED)
    actions.flaky_seed(SEED + 1)
    trials = []
    for tok in SPEC.split(","):
        pstr, arm, n = tok.split(":")
        trials += [(float(pstr), arm)] * int(n)
    random.shuffle(trials)                       # 试验顺序随机化
    base = probe_stable(URL, 12) or 1.0
    v = CanaryVerifier(NS, URL, baseline_sr=base, recover_threshold=RECOVER,
                       fault_settle_s=FAULT_SETTLE, action_settle_s=ACTION_SETTLE,
                       samples=SAMPLES, recover_max_wait=READY_WAIT, settled_always=True)
    print("E6 base=%.3f svc=%s rate=%d trials=%d seed=%d order=%s"
          % (base, SVC, RATE, len(trials), SEED,
             ",".join("%.1f/%s" % t for t in trials)), flush=True)
    fp = open(OUT, "w")
    rows = []
    for i, (p, arm) in enumerate(trials):
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(WATCHDOG)
        try:
            r, did = run_trial(v, arm, p)
        except _TO:
            signal.alarm(0)
            try:
                opfaults.cleanup("net_loss_pods", SVC, NS)
            except Exception:
                pass
            probe_stable(URL, 8, retries=6, wait=8, threshold=0.9)
            print(json.dumps({"i": i, "p": p, "arm": arm, "skip": "watchdog"}), flush=True)
            continue
        except Exception as e:
            signal.alarm(0)
            try:
                opfaults.cleanup("net_loss_pods", SVC, NS)
            except Exception:
                pass
            probe_stable(URL, 8, retries=6, wait=8, threshold=0.9)
            print(json.dumps({"i": i, "p": p, "arm": arm, "skip": str(e)[:80]}), flush=True)
            continue
        signal.alarm(0)
        y_true = 1 if p >= P1 else 0
        row = {"i": i, "p": p, "arm": arm, "y_true": y_true,
               "verdict": r["verdict"] if "verdict" in r else
                          ("approved" if r["approved"] else "rejected"),
               "approved": int(bool(r["approved"])), "mode": r.get("mode"),
               "n_replays": r.get("n_replays"), "n_invalid": r.get("n_invalid"),
               "did_fix_seq": did, "wall_s": r.get("wall_s"),
               "sprt": r.get("sprt"), "replays": slim_replays(r.get("replays"))}
        rows.append(row)
        fp.write(json.dumps(row, ensure_ascii=False) + "\n"); fp.flush()
        print(json.dumps({k: row[k] for k in
                          ("i", "p", "arm", "verdict", "mode", "n_replays", "did_fix_seq")},
                         ensure_ascii=False), flush=True)
        probe_stable(URL, 8, retries=4, wait=6, threshold=0.9)   # 回基线再进下一试验
    fp.close()

    summ = {}
    for p in sorted({r["p"] for r in rows}):
        for arm in ("single", "sprt", "sprtp"):
            rs = [r for r in rows if r["p"] == p and r["arm"] == arm]
            if not rs:
                continue
            ap = sum(1 for r in rs if r["approved"])
            ab = sum(1 for r in rs if str(r["verdict"]).startswith("abstain"))
            modes = {}
            for r in rs:
                modes[r["mode"]] = modes.get(r["mode"], 0) + 1
            # 路由分解：首个有效复现的门控类别
            first_gate = {}
            for r in rs:
                g = next((x["gate"] for x in r["replays"] if x["gate"] != "invalid"), None)
                first_gate[g] = first_gate.get(g, 0) + 1
            walls = [r["wall_s"] for r in rs if r.get("wall_s")]
            reps = [r["n_replays"] for r in rs if r.get("n_replays")]
            summ["%.1f/%s" % (p, arm)] = {
                "n": len(rs), "n_approve": ap,
                "approve_rate": round(ap / len(rs), 3),
                "approve_CI95": list(wilson(ap, len(rs))),
                "n_abstain": ab, "modes": modes, "first_gate": first_gate,
                "mean_replays": round(sum(reps) / len(reps), 2) if reps else None,
                "mean_wall_s": round(sum(walls) / len(walls), 1) if walls else None}
    out = {"baseline": base, "alpha_tilde": round(ALPHA_TILDE, 4),
           "config": {"fault": "net_loss_pods", "rate": RATE, "svc": SVC,
                      "action": "flaky_restart(true Bernoulli)", "seed": SEED,
                      "p0": P0, "p1": P1, "alpha": ALPHA, "beta": BETA, "k_max": KMAX,
                      "samples": SAMPLES, "action_settle": ACTION_SETTLE,
                      "measurement": "settled_always", "spec": SPEC},
           "summary": summ}
    json.dump(out, open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("E6_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    print("E6_DONE", flush=True)


if __name__ == "__main__":
    main()
