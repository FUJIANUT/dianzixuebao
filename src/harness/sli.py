"""SLI 探针。
- probe()：宿主机经 HTTP 访问（需 port-forward；高负载下端口转发易被 reset，仅备用）。
- probe_incluster()：集群内 prober pod 用 curl 探测（robust，避开 port-forward），推荐。
"""
from __future__ import annotations
import subprocess
import time
import urllib.error
import urllib.request


def probe(url: str, n: int = 30, timeout: float = 5.0) -> dict:
    ok = 0
    lat = []
    for _ in range(n):
        t0 = time.time()
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                code = r.getcode()
            if 200 <= code < 400:
                ok += 1
        except Exception:
            pass
        lat.append(time.time() - t0)
    lat.sort()

    def pct(p):
        return lat[min(len(lat) - 1, int(p * len(lat)))] if lat else 0.0

    return {"success_rate": ok / n if n else 0.0,
            "p50": round(pct(0.5), 4), "p95": round(pct(0.95), 4), "n": n}


def probe_incluster(url: str, n: int = 20, timeout: int = 8,
                    prober: str = "prober", prober_ns: str = "default") -> dict:
    """从集群内 prober pod 探测，避开 port-forward 在负载下被 reset 的问题。
    timeout 默认 8s：共享工作站上 kube-proxy/conntrack 偶发 +5s 停顿（与故障无关的
    环境长尾），5s 截止会把健康请求误计为失败、压低基线；8s 对所有臂/故障一致放宽。"""
    script = ('for i in $(seq %d); do '
              'curl -s -o /dev/null -w "%%{http_code}\\n" --max-time %d "%s" 2>/dev/null '
              '|| echo 000; done' % (n, timeout, url))
    try:
        p = subprocess.run(["kubectl", "exec", "-n", prober_ns, prober, "--", "sh", "-c", script],
                           capture_output=True, text=True, timeout=n * timeout + 40)
        codes = [c for c in p.stdout.split() if c]
        ok = sum(1 for c in codes if c == "200")
        tot = len(codes)
        # codes: 按时间序的逐次探测码流（确定性门控的零成本输入，见 gate.py）
        return {"success_rate": ok / tot if tot else 0.0, "ok": ok, "n": tot, "codes": codes}
    except Exception as e:
        return {"success_rate": 0.0, "ok": 0, "n": 0, "codes": [], "error": str(e)[:100]}


def probe_stable(url, samples=12, retries=3, wait=8, threshold=0.9,
                 prober="prober", prober_ns="default"):
    """恢复测量：多次探测取稳态最大成功率，消除 gRPC 重连预热噪声；达阈值即早退。
    对真正恢复的动作会等到预热后的高值；对真正失败的动作保持低值。"""
    best = 0.0
    for k in range(max(1, retries)):
        sr = probe_incluster(url, samples, prober=prober, prober_ns=prober_ns)["success_rate"]
        if sr > best:
            best = sr
        if best >= threshold:
            break
        if k < retries - 1:
            time.sleep(wait)
    return best


def _deploy_ready(target, ns, kubectl="kubectl"):
    try:
        r = subprocess.run([kubectl, "get", "deploy", target, "-n", ns, "-o",
                            "jsonpath={.status.readyReplicas}"],
                           capture_output=True, text=True, timeout=20)
        return (r.stdout.strip() or "0") != "0"
    except Exception:
        return False


def measure_recovery(url, target, ns, samples=12, threshold=0.9, max_wait=90, step=10,
                     prober="prober", prober_ns="default"):
    """测恢复：等 gRPC 重连退避后的稳态 SLI，但仅当目标 deploy 已就绪时才继续等
    （失败动作 deploy 不就绪→立即返回低值，不浪费时间）。达阈值早退。
    注意：best-of(取历史最大)语义仅对"无持续注入物"的故障安全；持续注入故障的
    瞬时逃逸高值会被锁定为结论（误批来源），须改用 measure_settled。"""
    best = probe_incluster(url, samples, prober=prober, prober_ns=prober_ns)["success_rate"]
    elapsed = 0
    while best < threshold and elapsed < max_wait:
        if not _deploy_ready(target, ns):
            break
        time.sleep(step)
        elapsed += step
        sr = probe_incluster(url, samples, prober=prober, prober_ns=prober_ns)["success_rate"]
        if sr > best:
            best = sr
    return best


def measure_settled(url, target, ns, samples=15, settle_s=10, ready_wait=60, step=5,
                    prober="prober", prober_ns="default"):
    """稳态恢复测量（配合注入保持使用）：等目标 deploy 就绪(限时)→固定沉降→
    单窗口探测取"当次值"。与 measure_recovery 的关键区别：不取历史最大、不达阈早退，
    杜绝"换 Pod 瞬时逃出注入窗口的虚高 SLI 被锁定为结论"。"""
    waited = 0
    while waited < ready_wait and not _deploy_ready(target, ns):
        time.sleep(step)
        waited += step
    if _deploy_ready(target, ns):
        time.sleep(settle_s)
    return probe_incluster(url, samples, prober=prober, prober_ns=prober_ns)["success_rate"]
