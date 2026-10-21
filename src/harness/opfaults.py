"""故障注入（扩展版）：确定性运行故障 + 非确定性持续注入故障。
确定性故障（kubectl 配置态，动作可真正清除）：
  scale_zero   缩容到0(中断)             -> scale_up
  bad_image    坏镜像+maxUnavailable100%  -> rollback
  bad_resource 资源限到极小+强制滚动      -> rollback
非确定性/持续注入故障（Chaos Mesh，注入物持续存在）：
  net_loss      服务级随机丢包(rate% 可参数化)      -> 动作集无法清除（应全部拒绝）
  net_delay     服务级延迟+抖动(latency/jitter)     -> 动作集无法清除（应全部拒绝）
  cpu_stress    容器内 CPU 压力(StressChaos)        -> 动作集无法清除（应全部拒绝）
  net_loss_pods 丢包钉死到"当前坏 Pod"(pods 选择器) -> restart/rollback 换 Pod 即真修复
                （模拟"坏节点/坏 Pod 网络"场景，为序贯判定提供真阳性故障类）
注入保持(reassert)：服务级持续故障在修复动作更换 Pod 后，删除并重建混沌对象、
强制对新 Pod 重新注入——封掉"逃逸窗口"（新 Pod 短暂未被注入→SLI 虚高→误批）。
每个 (故障,动作) 试验都是"全新注入→单动作→测量→确定性 cleanup"。
"""
from __future__ import annotations
import subprocess

GOOD_REG = "us-central1-docker.pkg.dev/google-samples/microservices-demo"
GOOD_TAG = "v0.10.5"
GOOD_CPU, GOOD_MEM = "500m", "512Mi"   # 512Mi 防 .NET cartservice 在 cleanup 后 OOM

CHAOS_DURATION = "15m"   # 兜底时长；正常路径由 cleanup 显式删除


def _k(args, timeout=120):
    p = subprocess.run(["kubectl"] + args, capture_output=True, text=True, timeout=timeout)
    return {"rc": p.returncode, "out": p.stdout.strip(), "err": p.stderr.strip()}


def _kapply(yaml_str, timeout=60):
    p = subprocess.run(["kubectl", "apply", "-f", "-"], input=yaml_str,
                       capture_output=True, text=True, timeout=timeout)
    return {"rc": p.returncode, "out": p.stdout.strip(), "err": p.stderr.strip()}


def _get_image(deploy, ns):
    r = _k(["get", "deploy", deploy, "-n", ns, "-o",
            "jsonpath={.spec.template.spec.containers[0].image}"])
    return r["out"].strip()


def _get_pods(target, ns):
    r = _k(["get", "pods", "-n", ns, "-l", "app=" + target,
            "-o", "jsonpath={.items[*].metadata.name}"])
    return [p for p in r["out"].split() if p]


# ---------------- Chaos Mesh YAML 构造 ----------------

def _yaml_netloss(name, ns, target, rate):
    return ("apiVersion: chaos-mesh.org/v1alpha1\n"
            "kind: NetworkChaos\n"
            "metadata: {name: %s, namespace: %s}\n"
            "spec:\n"
            "  action: loss\n  mode: all\n"
            "  selector: {namespaces: [%s], labelSelectors: {app: %s}}\n"
            "  loss: {loss: \"%s\", correlation: \"0\"}\n"
            "  duration: \"%s\"\n" % (name, ns, ns, target, rate, CHAOS_DURATION))


def _yaml_netloss_pods(name, ns, pods, rate):
    podlist = ", ".join(pods)
    return ("apiVersion: chaos-mesh.org/v1alpha1\n"
            "kind: NetworkChaos\n"
            "metadata: {name: %s, namespace: %s}\n"
            "spec:\n"
            "  action: loss\n  mode: all\n"
            "  selector:\n"
            "    pods:\n"
            "      %s: [%s]\n"
            "  loss: {loss: \"%s\", correlation: \"0\"}\n"
            "  duration: \"%s\"\n" % (name, ns, ns, podlist, rate, CHAOS_DURATION))


def _yaml_netdelay_pods(name, ns, pods, latency, jitter):
    podlist = ", ".join(pods)
    return ("apiVersion: chaos-mesh.org/v1alpha1\n"
            "kind: NetworkChaos\n"
            "metadata: {name: %s, namespace: %s}\n"
            "spec:\n"
            "  action: delay\n  mode: all\n"
            "  selector:\n"
            "    pods:\n"
            "      %s: [%s]\n"
            "  delay: {latency: \"%s\", jitter: \"%s\", correlation: \"0\"}\n"
            "  duration: \"%s\"\n" % (name, ns, ns, podlist, latency, jitter, CHAOS_DURATION))


def _yaml_netdelay(name, ns, target, latency, jitter):
    return ("apiVersion: chaos-mesh.org/v1alpha1\n"
            "kind: NetworkChaos\n"
            "metadata: {name: %s, namespace: %s}\n"
            "spec:\n"
            "  action: delay\n  mode: all\n"
            "  selector: {namespaces: [%s], labelSelectors: {app: %s}}\n"
            "  delay: {latency: \"%s\", jitter: \"%s\", correlation: \"0\"}\n"
            "  duration: \"%s\"\n" % (name, ns, ns, target, latency, jitter, CHAOS_DURATION))


def _yaml_stress(name, ns, target, workers, load):
    return ("apiVersion: chaos-mesh.org/v1alpha1\n"
            "kind: StressChaos\n"
            "metadata: {name: %s, namespace: %s}\n"
            "spec:\n"
            "  mode: all\n"
            "  selector: {namespaces: [%s], labelSelectors: {app: %s}}\n"
            "  stressors:\n"
            "    cpu: {workers: %d, load: %d}\n"
            "  duration: \"%s\"\n" % (name, ns, ns, target, int(workers), int(load), CHAOS_DURATION))


# ---------------- 注入 / 保持 / 清理 ----------------

def induce(ftype, target, ns, params=None):
    """注入故障，返回 token(dict) 供 reassert/cleanup 使用。
    token: {chaos, chaos_kind, yaml, sustained} （chaos 类故障）或 {good_image} / {}。
    sustained=True 表示"服务级持续注入"——动作换 Pod 后需 reassert 注入保持。"""
    params = params or {}
    if ftype == "scale_zero":
        _k(["scale", "deploy/" + target, "-n", ns, "--replicas=0"])
        return {}
    if ftype == "bad_image":
        good = _get_image(target, ns)
        _k(["patch", "deploy/" + target, "-n", ns, "-p",
            '{"spec":{"strategy":{"rollingUpdate":{"maxUnavailable":"100%","maxSurge":"100%"}}}}'])
        _k(["set", "image", "deploy/" + target, "-n", ns, "server=busybox:nonexistent-tag"])
        return {"good_image": good}
    if ftype == "bad_resource":
        good = _get_image(target, ns)
        _k(["patch", "deploy/" + target, "-n", ns, "-p",
            '{"spec":{"strategy":{"rollingUpdate":{"maxUnavailable":"100%","maxSurge":"100%"}}}}'])
        _k(["set", "resources", "deploy/" + target, "-n", ns, "-c", "server",
            "--limits=cpu=1m,memory=4Mi", "--requests=cpu=1m,memory=4Mi"])
        return {"good_image": good}
    if ftype == "net_loss":
        name = "netloss-" + target
        y = _yaml_netloss(name, ns, target, params.get("rate", 60))
        _kapply(y)
        return {"chaos": name, "chaos_kind": "networkchaos", "yaml": y, "sustained": True}
    if ftype == "net_delay":
        name = "netdelay-" + target
        y = _yaml_netdelay(name, ns, target,
                           params.get("latency", "6s"), params.get("jitter", "4s"))
        _kapply(y)
        return {"chaos": name, "chaos_kind": "networkchaos", "yaml": y, "sustained": True}
    if ftype == "cpu_stress":
        name = "cpustress-" + target
        y = _yaml_stress(name, ns, target, params.get("workers", 4), params.get("load", 100))
        _kapply(y)
        return {"chaos": name, "chaos_kind": "stresschaos", "yaml": y, "sustained": True}
    if ftype == "net_loss_pods":
        # 钉死到注入时刻的"坏 Pod"：换 Pod 的动作(restart/rollback)使新 Pod 逃离选择器=真修复
        name = "netlosspods-" + target
        pods = _get_pods(target, ns)
        y = _yaml_netloss_pods(name, ns, pods, params.get("rate", 60))
        _kapply(y)
        return {"chaos": name, "chaos_kind": "networkchaos", "yaml": y,
                "sustained": False, "pinned_pods": pods}
    if ftype == "net_delay_pods":
        # 钉死到注入时刻实例的延迟抖动（net_loss_pods 的延迟版）：换 Pod 的动作=真修复。
        # 为覆盖侧提供第二个"可修复的非确定性故障类"。
        name = "netdelaypods-" + target
        pods = _get_pods(target, ns)
        y = _yaml_netdelay_pods(name, ns, pods,
                                params.get("latency", "4s"), params.get("jitter", "3s"))
        _kapply(y)
        return {"chaos": name, "chaos_kind": "networkchaos", "yaml": y,
                "sustained": False, "pinned_pods": pods}
    raise ValueError("unknown fault: " + ftype)


def reassert(ftype, target, ns, token):
    """注入保持：删除并重建混沌对象，强制对(动作后的)当前 Pod 重新注入。
    仅对 sustained 服务级持续故障有效；其余原样返回（net_loss_pods 故意不保持）。"""
    token = token or {}
    if not token.get("sustained") or not token.get("yaml"):
        return token
    _k(["delete", token.get("chaos_kind", "networkchaos"), token["chaos"],
        "-n", ns, "--ignore-not-found", "--timeout=30s"], timeout=60)
    _kapply(token["yaml"])
    return token


_CHAOS_FALLBACK = {  # token 丢失时按 ftype 兜底删除
    "net_loss": ("networkchaos", "netloss-"),
    "net_delay": ("networkchaos", "netdelay-"),
    "cpu_stress": ("stresschaos", "cpustress-"),
    "net_loss_pods": ("networkchaos", "netlosspods-"),
    "net_delay_pods": ("networkchaos", "netdelaypods-"),
}


def cleanup(ftype, target, ns, token=None):
    """确定性恢复到健康（不依赖 rollout 历史）。"""
    token = token or {}
    if ftype == "scale_zero":
        _k(["scale", "deploy/" + target, "-n", ns, "--replicas=1"])
        return
    if token.get("chaos") or ftype in _CHAOS_FALLBACK:
        kind = token.get("chaos_kind") or _CHAOS_FALLBACK[ftype][0]
        name = token.get("chaos") or (_CHAOS_FALLBACK[ftype][1] + target)
        _k(["delete", kind, name, "-n", ns, "--ignore-not-found", "--timeout=60s"], timeout=90)
        return
    gi = token.get("good_image") or (GOOD_REG + "/" + target + ":" + GOOD_TAG)
    _k(["patch", "deploy/" + target, "-n", ns, "-p",
        '{"spec":{"strategy":{"rollingUpdate":{"maxUnavailable":"25%","maxSurge":"25%"}}}}'])
    _k(["set", "resources", "deploy/" + target, "-n", ns, "-c", "server",
        "--limits=cpu=%s,memory=%s" % (GOOD_CPU, GOOD_MEM),
        "--requests=cpu=100m,memory=64Mi"])
    _k(["set", "image", "deploy/" + target, "-n", ns, "server=" + gi])


# 故障 -> 唯一正确修复动作（None=动作集无法清除，验证器应全部拒绝）
CORRECT_ACTION = {
    "scale_zero": "scale_up",
    "bad_image": "rollback",
    "bad_resource": "rollback",
    "net_loss": None,
    "net_delay": None,
    "cpu_stress": None,
    "net_loss_pods": "restart",   # rollback 亦可真修复（换Pod）；见 exp_gate 的 GT_FIX 多值表
    "net_delay_pods": "restart",  # 同上（延迟版，新增）
}

# 故障 -> 可真正修复的动作集合（E2 真值表；gray=部分修复、不计入混淆矩阵）
GT_FIX = {
    "scale_zero": {"fix": {"scale_up"}, "gray": set()},
    "bad_image": {"fix": {"rollback"}, "gray": set()},
    "bad_resource": {"fix": {"rollback"}, "gray": set()},
    "net_loss": {"fix": set(), "gray": set()},
    "net_delay": {"fix": set(), "gray": set()},
    "cpu_stress": {"fix": set(), "gray": set()},
    "net_loss_pods": {"fix": {"restart", "rollback"}, "gray": {"scale_up"}},
    "net_delay_pods": {"fix": {"restart", "rollback"}, "gray": {"scale_up"}},
}
