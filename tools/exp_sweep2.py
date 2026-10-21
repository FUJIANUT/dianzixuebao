"""E_sweep-r：真随机执行器可靠度扫描 + 三判定规则的真实序贯判定。

与 E_sweep（分层配额 round(p*N)）的区别：
  1) 执行器逐次独立抛硬币（Bernoulli(p)，显式种子）；
  2) 判定不再用自助重采样：把真实复现流按到达顺序切分为判定回合，SPRT / 固定5次多数表决 /
     等设计错误率固定样本二项检验(n*,k*) 三规则各自在同一物理流上顺序消费、输出真实判定——
     回应"表4主要是解析/蒙特卡洛结果"；自助推导仍另行输出以供对照；
  3) 序列独立性检验：对每档 X 序列报告 Wald–Wolfowitz runs 检验 z / p 值与 lag-1 自相关——
     回应"不能仅凭 did_fix→X=1 证明 i.i.d."。

固定样本二项检验设计：给定 (p0,p1,alpha,beta)，取最小 n* 使存在 k*：
  P[Bin(n*,p0) >= k*] <= alpha 且 P[Bin(n*,p1) <= k*-1] <= beta。
默认参数 (0.5,0.9,0.05,0.10) 下 n*=11, k*=9（脚本内解析计算并写入 summary）。

环境：PSPEC="0.3:30,0.5:60,0.7:60,0.9:50"（每档复现数）、SVC/SAMPLES/PROBE_TIMEOUT/
RECOVER/FAULT_SETTLE/ACTION_SETTLE/READY_WAIT/NOOP_SETTLE/WATCHDOG/SEED。
输出：results/exp_sweep2.jsonl + exp_sweep2_summary.json。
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
import gate as gatemod                          # noqa: E402
import opfaults                                 # noqa: E402
from sli import probe_incluster, probe_stable, _deploy_ready   # noqa: E402
from sprt import SPRT, CONTINUE, ACCEPT_H1, majority  # noqa: E402

NS = os.environ.get("CANARY_NS", "canary")
URL = os.environ.get("CANARY_URL", "http://frontend.canary.svc.cluster.local/")
SVC = os.environ.get("SVC", "productcatalogservice")
PSPEC = os.environ.get("PSPEC", "0.3:30,0.5:60,0.7:60,0.9:50")
SAMPLES = int(os.environ.get("SAMPLES", "10"))
PTIMEOUT = int(os.environ.get("PROBE_TIMEOUT", "5"))
RECOVER = float(os.environ.get("RECOVER", "0.9"))
FAULT_SETTLE = int(os.environ.get("FAULT_SETTLE", "8"))
ACTION_SETTLE = int(os.environ.get("ACTION_SETTLE", "12"))
READY_WAIT = int(os.environ.get("READY_WAIT", "90"))
NOOP_SETTLE = int(os.environ.get("NOOP_SETTLE", "5"))
WATCHDOG = int(os.environ.get("WATCHDOG", "150"))
SEED = int(os.environ.get("SEED", "20260819"))
P0, P1, ALPHA, BETA = 0.5, 0.9, 0.05, 0.10
KMAX = int(os.environ.get("K_MAX", "7"))
KFIX = int(os.environ.get("K_FIXED", "5"))
OUT = os.path.join(HERE, "..", "results", "exp_sweep2.jsonl")
SUMMARY = os.path.join(HERE, "..", "results", "exp_sweep2_summary.json")
ALPHA_TILDE = ALPHA / (1 - BETA)
_rng = random.Random(SEED)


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


def binom_tail_ge(n, k, p):
    """P[Bin(n,p) >= k]"""
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


def design_fixed_test(p0=P0, p1=P1, alpha=ALPHA, beta=BETA, n_max=60):
    """等设计错误率固定样本二项检验：最小 n* 与临界 k*（批准当 successes >= k*）。"""
    for n in range(1, n_max + 1):
        for k in range(n, 0, -1):
            a = binom_tail_ge(n, k, p0)
            if a > alpha:
                break
            b = 1.0 - binom_tail_ge(n, k, p1)
            if b <= beta:
                return n, k, round(a, 4), round(b, 4)
    raise RuntimeError("no fixed-sample design found")


def runs_test(xs):
    """Wald–Wolfowitz runs 检验（二值序列随机性）：返回 (runs, z, p双侧)。"""
    n1 = sum(xs)
    n0 = len(xs) - n1
    if n1 == 0 or n0 == 0:
        return (1, 0.0, 1.0)
    runs = 1 + sum(1 for i in range(1, len(xs)) if xs[i] != xs[i - 1])
    mu = 1 + 2.0 * n1 * n0 / (n1 + n0)
    var = 2.0 * n1 * n0 * (2.0 * n1 * n0 - n1 - n0) / ((n1 + n0) ** 2 * (n1 + n0 - 1))
    if var <= 0:
        return (runs, 0.0, 1.0)
    z = (runs - mu) / math.sqrt(var)
    pval = 2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(z) / math.sqrt(2))))
    return (runs, round(z, 3), round(pval, 4))


def lag1_autocorr(xs):
    n = len(xs)
    if n < 3:
        return 0.0
    m = sum(xs) / n
    den = sum((x - m) ** 2 for x in xs)
    if den == 0:
        return 0.0
    num = sum((xs[i] - m) * (xs[i + 1] - m) for i in range(n - 1))
    return round(num / den, 4)


def one_replay(base, did_fix):
    """一次独立复现（同 E_sweep）：scale→0 注入→探故障态→真复位或空操作→稳态测量。"""
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(WATCHDOG)
    try:
        import time
        opfaults.induce("scale_zero", SVC, NS)
        time.sleep(FAULT_SETTLE)
        pf = probe_incluster(URL, SAMPLES, timeout=PTIMEOUT)
        g = gatemod.decide(pf["success_rate"], pf.get("codes", []), base, recover_threshold=RECOVER)
        if did_fix:
            opfaults.cleanup("scale_zero", SVC, NS)
            waited = 0
            while waited < READY_WAIT and not _deploy_ready(SVC, NS):
                time.sleep(5); waited += 5
            sa = 0.0; warm = 0
            while True:   # 确定性故障无持续注入物/逃逸窗口，就绪后轮询达阈早退吸收 gRPC 预热尾
                sr = probe_incluster(URL, SAMPLES, timeout=PTIMEOUT)["success_rate"]
                if sr > sa:
                    sa = sr
                if sa >= RECOVER or warm >= ACTION_SETTLE:
                    break
                time.sleep(6); warm += 6
        else:
            time.sleep(NOOP_SETTLE)
            sa = probe_incluster(URL, SAMPLES, timeout=PTIMEOUT)["success_rate"]
        X = 1 if (base and sa / base >= RECOVER) else 0
        return X, round(pf["success_rate"], 3), round(sa, 3), g["class"]
    finally:
        signal.alarm(0)
        try:
            opfaults.cleanup("scale_zero", SVC, NS)
        except Exception:
            pass


def replay_verdicts_sprt(xs, k_max=KMAX):
    """把真实流按顺序切分为 SPRT 判定回合（截断→弃权），返回逐回合判定。"""
    out, s = [], SPRT(P0, P1, ALPHA, BETA)
    used = 0
    for x in xs:
        st = s.update(x)
        used += 1
        if st == ACCEPT_H1:
            out.append({"verdict": "approve", "n": used}); s = SPRT(P0, P1, ALPHA, BETA); used = 0
        elif st != CONTINUE:
            out.append({"verdict": "reject", "n": used}); s = SPRT(P0, P1, ALPHA, BETA); used = 0
        elif used >= k_max:
            out.append({"verdict": "abstain", "n": used}); s = SPRT(P0, P1, ALPHA, BETA); used = 0
    return out


def replay_verdicts_blocks(xs, n_block, k_need):
    """固定样本规则：按顺序切块，successes >= k_need 即批准。"""
    out = []
    for i in range(0, len(xs) - n_block + 1, n_block):
        blk = xs[i:i + n_block]
        out.append({"verdict": "approve" if sum(blk) >= k_need else "reject", "n": n_block})
    return out


def bootstrap_arms(xs, nfix, kfix_needed, boot=20000):
    """自助推导（对照用途，与 E_sweep 同法）。"""
    rng = random.Random(1)
    n = len(xs)
    php = sum(xs) / n
    maj = sum(1 for _ in range(boot)
              if majority([rng.choice(xs) for _ in range(KFIX)])) / boot
    fix = sum(1 for _ in range(boot)
              if sum(rng.choice(xs) for _ in range(nfix)) >= kfix_needed) / boot
    fa4 = 0
    for _ in range(boot):
        s = SPRT(P0, P1, ALPHA, BETA); st = CONTINUE
        for _ in range(KMAX):
            st = s.update(rng.choice(xs))
            if st != CONTINUE:
                break
        if st == ACCEPT_H1:
            fa4 += 1
    return php, round(maj, 4), round(fix, 4), round(fa4 / boot, 4)


def main():
    nfix, kneed, a_hat, b_hat = design_fixed_test()
    base = probe_stable(URL, 12) or 1.0
    pspec = [(float(a), int(b)) for a, b in
             (tok.split(":") for tok in PSPEC.split(","))]
    print("E_sweep-r base=%.3f pspec=%s seed=%d fixed_test=(n*=%d,k*=%d,a=%.4f,b=%.4f)"
          % (base, pspec, SEED, nfix, kneed, a_hat, b_hat), flush=True)
    fp = open(OUT, "w")
    summ = {}
    for p, ntot in pspec:
        xs, inval, rows = [], 0, 0
        while len(xs) < ntot:
            did = _rng.random() < p          # 真随机执行器：逐次独立抛硬币
            import time as _t
            _t0 = _t.time()
            try:
                X, sf, sa, gc = one_replay(base, did)
            except _TO:
                print(json.dumps({"p": p, "skip": "watchdog"}), flush=True); continue
            except Exception as e:
                print(json.dumps({"p": p, "skip": str(e)[:60]}), flush=True); continue
            man = (gc != "invalid")
            if man:
                xs.append(X)
            else:
                inval += 1
            rows += 1
            row = {"p": p, "i": rows, "X": X, "did_fix": did, "sli_faulted": sf,
                   "sli_after": sa, "gate": gc, "manifested": man,
                   "wall_s": round(_t.time() - _t0, 1)}
            fp.write(json.dumps(row, ensure_ascii=False) + "\n"); fp.flush()
            print(json.dumps(row, ensure_ascii=False), flush=True)
        php = sum(xs) / len(xs)
        runs, z, pv = runs_test(xs)
        v_sprt = replay_verdicts_sprt(xs)
        v_maj = replay_verdicts_blocks(xs, KFIX, KFIX // 2 + 1)
        v_fix = replay_verdicts_blocks(xs, nfix, kneed)

        def _agg(vs):
            na = sum(1 for v in vs if v["verdict"] == "approve")
            nb = sum(1 for v in vs if v["verdict"] == "abstain")
            return {"n_verdicts": len(vs), "n_approve": na, "n_abstain": nb,
                    "approve_rate": round(na / len(vs), 3) if vs else None,
                    "approve_CI95": list(wilson(na, len(vs))) if vs else None,
                    "mean_n": round(sum(v["n"] for v in vs) / len(vs), 2) if vs else None}
        bphp, bmaj, bfix, bsprt = bootstrap_arms(xs, nfix, kneed)
        summ["%.1f" % p] = {
            "n_manifested": len(xs), "n_invalid": inval,
            "p_hat": round(php, 3), "p_hat_CI95": list(wilson(sum(xs), len(xs))),
            "iid_checks": {"runs": runs, "runs_z": z, "runs_p": pv,
                           "lag1_autocorr": lag1_autocorr(xs)},
            "real_verdicts": {"sprt": _agg(v_sprt), "majority5": _agg(v_maj),
                              "fixed_test": _agg(v_fix)},
            "bootstrap": {"single": round(bphp, 4), "majority5": bmaj,
                          "fixed_test": bfix, "sprt": bsprt}}
        print("SWEEP2_P %.1f -> %s" % (p, json.dumps(summ["%.1f" % p], ensure_ascii=False)),
              flush=True)
    out = {"baseline": base, "alpha_tilde": round(ALPHA_TILDE, 4),
           "fixed_test_design": {"n": nfix, "k": kneed, "alpha_hat": a_hat, "beta_hat": b_hat},
           "config": {"fault": "scale_zero(replicas=0)",
                      "action": "flaky_restart(true Bernoulli per replay)",
                      "seed": SEED, "p0": P0, "p1": P1, "alpha": ALPHA, "beta": BETA,
                      "k_max": KMAX, "k_fixed": KFIX, "pspec": PSPEC},
           "summary": summ}
    json.dump(out, open(SUMMARY, "w"), ensure_ascii=False, indent=2)
    print("SWEEP2_SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)
    print("SWEEP2_DONE", flush=True)


if __name__ == "__main__":
    main()
