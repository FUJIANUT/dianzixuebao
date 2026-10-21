"""修复动作：经 kubectl 在指定命名空间执行（namespace 参数化，金丝雀/生产通用）。"""
from __future__ import annotations
import random
import subprocess

# ---- 偶发失效执行器（E6/E_sweep-r 用）----
# flaky_restart(p)：每次调用以真 Bernoulli(p) 决定是否真正执行 restart（逐次抛硬币，
# 非分层配额）。RNG 经 flaky_seed() 显式播种保证可复现；每次掷币结果追加进 FLAKY_LOG，
# 供实验脚本在每次复现后读取 did_fix 真值。
_flaky_rng = random.Random(0)
FLAKY_LOG: list = []


def flaky_seed(seed: int):
    global _flaky_rng
    _flaky_rng = random.Random(seed)
    FLAKY_LOG.clear()


def _k(args, timeout=120):
    p = subprocess.run(["kubectl"] + args, capture_output=True, text=True, timeout=timeout)
    return {"rc": p.returncode, "out": p.stdout.strip(), "err": p.stderr.strip()}


def rollback(deploy, ns):
    return _k(["rollout", "undo", "deploy/" + deploy, "-n", ns])


def scale(deploy, ns, replicas):
    return _k(["scale", "deploy/" + deploy, "-n", ns, "--replicas=" + str(replicas)])


def restart(deploy, ns):
    return _k(["rollout", "restart", "deploy/" + deploy, "-n", ns])


def set_resources(deploy, ns, cpu, mem, container="server"):
    return _k(["set", "resources", "deploy/" + deploy, "-n", ns, "-c", container,
               "--limits=cpu=%s,memory=%s" % (cpu, mem)])


def wait_rollout(deploy, ns, timeout=45):
    return _k(["rollout", "status", "deploy/" + deploy, "-n", ns,
               "--timeout=%ds" % timeout], timeout=timeout + 15)


def apply(kind, target, ns, **kw):
    """候选修复动作分发。"""
    if kind == "scale_up":
        return scale(target, ns, kw.get("replicas", 2))
    if kind == "scale_burst":   # 副作用动作：盲目大幅扩容(看似合理,实则不修根因且增资源压力)
        return scale(target, ns, kw.get("replicas", 8))
    if kind == "restart":
        return restart(target, ns)
    if kind == "flaky_restart":
        # 偶发失效的自动化修复：以概率 p 真正执行 restart，否则空操作（脚本本次未生效）。
        p = float(kw.get("p", 0.5))
        did = _flaky_rng.random() < p
        FLAKY_LOG.append({"p": p, "did_fix": bool(did)})
        if did:
            return restart(target, ns)
        return {"rc": 0, "out": "flaky_noop", "err": ""}
    if kind == "rollback":
        return rollback(target, ns)
    if kind == "reconfigure":
        return set_resources(target, ns, kw.get("cpu", "500m"), kw.get("mem", "256Mi"),
                             kw.get("container", "server"))
    raise ValueError("unknown action: " + kind)
