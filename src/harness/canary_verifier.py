"""金丝雀前置验证器（扩展版）。
复现故障 → 施加候选修复动作 → 测 SLI 是否恢复 → 给验证判定。
分离 fault_settle(故障即时显现) 与 action_settle(动作后需预热/gRPC重连)。

本文件保留原单发验证 pre_validate()（作为基线臂①），新增：
  _replay_once()        单次"复现→施加→(注入保持)→测量"周期，返回原始测量不下结论
  pre_validate_single() 臂②：单发 + 注入保持 + 稳态测量（工程修复，无门控）
  pre_validate_gated()  臂③/④（本文方法）：确定性门控 → 单发快路径 / 序贯判定(SPRT|多数) / 弃权
判定语义："宁可弃权、不可误批"——故障无法有效复现或序贯不收敛时一律不批准。
"""
from __future__ import annotations
import time

import actions
import gate as gatemod
import opfaults
from sli import probe_incluster as probe, measure_recovery, measure_settled
from sprt import SPRT, CONTINUE, ACCEPT_H1, majority


class _PhaseTimer:
    """分阶段耗时记录：mark(名) 记录自上次 mark 起的耗时。"""

    def __init__(self):
        self.t0 = time.time()
        self.last = self.t0
        self.phases = {}

    def mark(self, name):
        now = time.time()
        self.phases[name] = round(self.phases.get(name, 0.0) + (now - self.last), 1)
        self.last = now

    def total(self):
        return round(time.time() - self.t0, 1)


class CanaryVerifier:
    def __init__(self, canary_ns, canary_frontend_url, baseline_sr=1.0,
                 recover_threshold=0.9, fault_settle_s=8, action_settle_s=30, samples=15,
                 recover_max_wait=90, reset_replicas=None, settled_always=False):
        self.ns = canary_ns
        self.url = canary_frontend_url
        self.baseline_sr = baseline_sr
        self.recover_threshold = recover_threshold
        self.fault_settle_s = fault_settle_s
        self.action_settle_s = action_settle_s
        self.samples = samples
        self.recover_max_wait = recover_max_wait   # 降低=低保真金丝雀(等不及gRPC重连退避→对慢恢复动作假阴)
        self.reset_replicas = reset_replicas       # 非None时每次复现清理后把目标复位到该副本数(用于scale类动作的复现独立性)
        self.settled_always = settled_always       # 新增：对非持续注入故障也用稳态测量(§3.3 语义全覆盖，E6 用)——
                                                   # 非确定性钉死类故障+无效动作时，best-of 会把波动窗口最大值锁定为结论

    # ---------------- 原单发验证（基线臂①） ----------------

    def pre_validate(self, fault: dict, action: dict) -> dict:
        t = _PhaseTimer()
        token = opfaults.induce(fault["type"], fault["target"], self.ns,
                                fault.get("params"))
        t.mark("inject")
        time.sleep(self.fault_settle_s)
        t.mark("fault_settle")
        sli_faulted = probe(self.url, self.samples)["success_rate"]
        t.mark("probe_faulted")
        actions.apply(action["kind"], action["target"], self.ns, **action.get("params", {}))
        actions.wait_rollout(action["target"], self.ns)
        t.mark("action_rollout")
        time.sleep(self.action_settle_s)
        t.mark("action_settle")
        sli_after = measure_recovery(self.url, action["target"], self.ns, self.samples,
                                     max_wait=self.recover_max_wait)
        t.mark("measure")
        opfaults.cleanup(fault["type"], fault["target"], self.ns, token)
        actions.wait_rollout(fault["target"], self.ns)
        t.mark("cleanup")
        recovered = (sli_after / self.baseline_sr) if self.baseline_sr else 0.0
        predicted = max(0.0, min(1.0, recovered))
        return {"approved": predicted >= self.recover_threshold,
                "predicted_success": round(predicted, 3),
                "sli_faulted": round(sli_faulted, 3),
                "sli_after": round(sli_after, 3),
                "side_effect_risk": round(max(0.0, 1.0 - predicted), 3),
                "phases": t.phases, "wall_s": t.total()}

    # ---------------- 单次复现周期（新方法的共用底座） ----------------

    def _replay_once(self, fault: dict, action: dict, hold: bool = True) -> dict:
        """一次完整周期：注入→沉降→故障态探测(含码流)→动作→[注入保持]→恢复测量→清理。
        hold=True 时对 sustained 故障执行注入保持：动作 rollout 完成后删除重建混沌对象、
        再等故障沉降，并用稳态测量(measure_settled)取当次值——封掉逃逸窗口的两个来源。"""
        t = _PhaseTimer()
        token = opfaults.induce(fault["type"], fault["target"], self.ns, fault.get("params"))
        t.mark("inject")
        time.sleep(self.fault_settle_s)
        t.mark("fault_settle")
        pf = probe(self.url, self.samples)
        sli_faulted, codes = pf["success_rate"], pf.get("codes", [])
        t.mark("probe_faulted")
        actions.apply(action["kind"], action["target"], self.ns, **action.get("params", {}))
        actions.wait_rollout(action["target"], self.ns)
        t.mark("action_rollout")
        sustained = bool(token.get("sustained"))
        if sustained and hold:
            token = opfaults.reassert(fault["type"], fault["target"], self.ns, token)
            time.sleep(self.fault_settle_s)
            time.sleep(self.action_settle_s)
            t.mark("hold_settle")
            sli_after = measure_settled(self.url, action["target"], self.ns, self.samples,
                                        settle_s=5, ready_wait=self.recover_max_wait)
            t.mark("measure")
        elif self.settled_always:
            # 新增：§3.3 稳态测量语义对非持续注入故障同样生效（等就绪→固定沉降→单窗当次值），
            # 防止钉死类非确定性故障+无效动作时 best-of 把波动窗口最大值锁定为"已恢复"。
            sli_after = measure_settled(self.url, action["target"], self.ns, self.samples,
                                        settle_s=self.action_settle_s,
                                        ready_wait=self.recover_max_wait)
            t.mark("measure")
        else:
            time.sleep(self.action_settle_s)
            t.mark("action_settle")
            sli_after = measure_recovery(self.url, action["target"], self.ns, self.samples,
                                         max_wait=self.recover_max_wait)
            t.mark("measure")
        opfaults.cleanup(fault["type"], fault["target"], self.ns, token)
        actions.wait_rollout(fault["target"], self.ns)
        if self.reset_replicas is not None:   # 复位副本数，保证 scale 类动作各次复现独立同分布
            actions.scale(fault["target"], self.ns, self.reset_replicas)
            actions.wait_rollout(fault["target"], self.ns)
        t.mark("cleanup")
        rel_after = (sli_after / self.baseline_sr) if self.baseline_sr else 0.0
        return {"sli_faulted": round(sli_faulted, 3), "codes": codes,
                "sli_after": round(sli_after, 3),
                "predicted_success": round(max(0.0, min(1.0, rel_after)), 3),
                "recovered": rel_after >= self.recover_threshold,
                "sustained": sustained, "hold": bool(sustained and hold),
                "pinned": bool(token.get("pinned_pods")),
                "phases": t.phases, "wall_s": t.total()}

    # ---------------- 臂②：单发 + 注入保持（无门控） ----------------

    def pre_validate_single(self, fault: dict, action: dict, hold: bool = True) -> dict:
        r = self._replay_once(fault, action, hold=hold)
        return {"approved": bool(r["recovered"]), "verdict": "approved" if r["recovered"] else "rejected",
                "mode": "single_hold" if hold else "single",
                "predicted_success": r["predicted_success"],
                "sli_faulted": r["sli_faulted"], "sli_after": r["sli_after"],
                "n_replays": 1, "n_invalid": 0, "wall_s": r["wall_s"], "replays": [r]}

    # ---------------- 臂③/④：确定性门控 + 序贯判定（本文方法） ----------------

    def pre_validate_gated(self, fault: dict, action: dict, decision: str = "sprt",
                           k_max: int = 7, k_fixed: int = 5,
                           p0: float = 0.5, p1: float = 0.9,
                           alpha: float = 0.05, beta: float = 0.10,
                           manifest_margin: float = 0.8, det_sli: float = 0.05,
                           disp_th: float = 0.25, reproduce_retries: int = 2,
                           confirm_sustained_det: bool = True,
                           confirm_pinned_det: bool = False) -> dict:
        """门控三分流：
        deterministic → 单发快路径（成本与原验证器同）；
        nondeterministic → 注入保持下序贯复现：decision="sprt"(臂④) 或 "majority"(臂③，固定 k_fixed 次)；
        invalid（故障未有效复现，重试 reproduce_retries 次仍无效）→ 弃权 abstain_unreproducible。
        序贯到上限仍未决 → 弃权 abstain_undecided。弃权一律 approved=False。
        confirm_sustained_det：持续注入故障可因"就绪探针被打挂→endpoint 摘除→探针全败"
        伪装成确定性（E1 实测 net_loss30 出现 1 例）；为堵死该 γ 危险路径，sustained 故障的
        deterministic 分类须第 2 次复现确认（类别与结果一致才走快路径，否则降级为序贯）。"""
        t0 = time.time()
        replays, invalid = [], 0

        def _one():
            r = self._replay_once(fault, action, hold=True)
            r["gate"] = gatemod.decide(r["sli_faulted"], r["codes"], self.baseline_sr,
                                       recover_threshold=self.recover_threshold,
                                       manifest_margin=manifest_margin,
                                       det_sli=det_sli, disp_th=disp_th)
            replays.append(r)
            return r

        def _result(verdict, approved, mode, sprt_state=None):
            valid = [r for r in replays if r.get("gate", {}).get("class") != "invalid"]
            scores = [r["predicted_success"] for r in valid] or [0.0]
            return {"verdict": verdict, "approved": bool(approved), "mode": mode,
                    "decision": decision, "n_replays": len(valid), "n_invalid": invalid,
                    "sigma2_faulted": round(gatemod.variance([r["sli_faulted"] for r in valid]), 4),
                    "predicted_success": round(sum(scores) / len(scores), 3),
                    "gate_first": (replays[0].get("gate") if replays else None),
                    "sprt": sprt_state, "wall_s": round(time.time() - t0, 1),
                    "replays": replays}

        # 第 1 次复现（含"故障未复现"重试）
        first = None
        for _ in range(1 + max(0, reproduce_retries)):
            r = _one()
            if r["gate"]["class"] != "invalid":
                first = r
                break
            invalid += 1
        if first is None:
            return _result("abstain_unreproducible", False, "gate_invalid")

        seed = [first]   # 进入序贯判定的已得有效结果
        if first["gate"]["class"] == "deterministic":
            # 二次确认触发条件：持续注入型（原规则）；或注入物在位的钉死实例型
            # （confirm_pinned_det=True 时的路由扩展，新增——非确定性钉死故障可能
            #  在单次复现中"面具"为确定性，而其非持续语义原本直通快路径）。
            need_confirm = (confirm_sustained_det and first.get("sustained")) or \
                           (confirm_pinned_det and first.get("pinned"))
            if not need_confirm:
                return _result("approved" if first["recovered"] else "rejected",
                               first["recovered"], "single_gated")
            # 持续注入故障：确定性分类需二次复现确认
            conf = _one()
            if conf["gate"]["class"] == "invalid":
                invalid += 1
            elif (conf["gate"]["class"] == "deterministic"
                  and conf["recovered"] == first["recovered"]):
                return _result("approved" if first["recovered"] else "rejected",
                               first["recovered"], "single_gated_confirmed")
            else:
                seed.append(conf)   # 确认失败（类别漂移或结果不一致）→ 降级序贯

        # 非确定性（或确认失败降级）→ 序贯
        if decision == "majority":
            xs = [r["recovered"] for r in seed]
            budget_invalid = reproduce_retries
            while len(xs) < k_fixed:
                r = _one()
                if r["gate"]["class"] == "invalid":
                    invalid += 1
                    budget_invalid -= 1
                    if budget_invalid < 0:
                        return _result("abstain_unreproducible", False, "sequential_majority")
                    continue
                xs.append(r["recovered"])
            ok = majority(xs)
            return _result("approved" if ok else "rejected", ok, "sequential_majority")

        s = SPRT(p0=p0, p1=p1, alpha=alpha, beta=beta)
        st = CONTINUE
        for r in seed:
            st = s.update(r["recovered"])
            if st != CONTINUE:
                break
        budget_invalid = reproduce_retries
        while st == CONTINUE and s.n < k_max:
            r = _one()
            if r["gate"]["class"] == "invalid":
                invalid += 1
                budget_invalid -= 1
                if budget_invalid < 0:
                    return _result("abstain_unreproducible", False, "sequential_sprt", s.state())
                continue
            st = s.update(r["recovered"])
        if st == CONTINUE:
            return _result("abstain_undecided", False, "sequential_sprt", s.state())
        ok = (st == ACCEPT_H1)
        return _result("approved" if ok else "rejected", ok, "sequential_sprt", s.state())
