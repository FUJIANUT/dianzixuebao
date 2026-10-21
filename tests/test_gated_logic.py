"""pre_validate_gated 判定逻辑打桩测试（离线，无集群）：用脚本化的假复现序列驱动验证器，
覆盖 快路径/持续注入二次确认/降级序贯/SPRT批准/拒绝/弃权/复现失败弃权 全部分支。
运行：python3 tests/test_gated_logic.py （兼容 pytest）。"""
import os
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src", "harness"))
from canary_verifier import CanaryVerifier  # noqa: E402

OK15 = ["200"] * 15      # 故障未显现（invalid）
DEAD15 = ["000"] * 15    # 彻底压垮（deterministic）
MIX15 = ["200"] * 5 + ["000"] * 5 + ["200", "000", "200", "000", "200"]  # 波动（nondet）


def replay(codes, sli_faulted, recovered, sustained):
    return {"sli_faulted": sli_faulted, "codes": codes,
            "sli_after": 1.0 if recovered else 0.2,
            "predicted_success": 1.0 if recovered else 0.2,
            "recovered": recovered, "sustained": sustained, "hold": sustained,
            "wall_s": 1.0}


class FakeVerifier(CanaryVerifier):
    """脚本化 _replay_once：按预置序列出牌；耗尽则重复最后一张。"""

    def __init__(self, script):
        super().__init__("canary", "http://fake/", baseline_sr=1.0)
        self.script = list(script)
        self.used = 0

    def _replay_once(self, fault, action, hold=True):
        r = self.script[min(self.used, len(self.script) - 1)]
        self.used += 1
        return dict(r)


F = {"type": "x", "target": "svc"}
A = {"kind": "restart", "target": "svc"}


def test_fast_path_nonsustained():
    v = FakeVerifier([replay(DEAD15, 0.0, True, sustained=False)])
    r = v.pre_validate_gated(F, A)
    assert r["verdict"] == "approved" and r["mode"] == "single_gated" and r["n_replays"] == 1, r


def test_sustained_det_confirmed():
    # 持续注入 + 确定性：第2次确认一致 → 快路径(confirmed)，恰用 2 次复现
    v = FakeVerifier([replay(DEAD15, 0.0, False, True), replay(DEAD15, 0.0, False, True)])
    r = v.pre_validate_gated(F, A)
    assert r["verdict"] == "rejected" and r["mode"] == "single_gated_confirmed", r
    assert v.used == 2, v.used


def test_sustained_det_mask_degrades_to_sprt():
    # γ 危险路径：第1次"确定性面具"(rel=0)，第2次现出波动原形 → 降级序贯，最终拒绝
    script = [replay(DEAD15, 0.0, True, True)] + [replay(MIX15, 0.4, False, True)] * 6
    v = FakeVerifier(script)
    r = v.pre_validate_gated(F, A)
    assert r["mode"] == "sequential_sprt", r
    assert r["verdict"] == "rejected" and not r["approved"], r


def test_sprt_approves_reliable_action():
    script = [replay(MIX15, 0.4, True, True)] * 7
    v = FakeVerifier(script)
    r = v.pre_validate_gated(F, A)
    assert r["verdict"] == "approved" and r["mode"] == "sequential_sprt", r
    assert r["n_replays"] <= 6, r   # 早停：连续成功约5次即批准

def test_sprt_rejects_bad_action():
    script = [replay(MIX15, 0.4, False, True)] * 7
    v = FakeVerifier(script)
    r = v.pre_validate_gated(F, A)
    assert r["verdict"] == "rejected" and r["n_replays"] <= 3, r

def test_sprt_ambiguous_abstains():
    # 3成1败循环：k_max 内难越界 → 弃权且不批准
    seq = [True, True, True, False] * 3
    script = [replay(MIX15, 0.4, x, True) for x in seq]
    v = FakeVerifier(script)
    r = v.pre_validate_gated(F, A, k_max=7)
    assert r["verdict"] == "abstain_undecided" and not r["approved"], r

def test_unreproducible_abstains():
    v = FakeVerifier([replay(OK15, 1.0, True, True)] * 4)
    r = v.pre_validate_gated(F, A, reproduce_retries=2)
    assert r["verdict"] == "abstain_unreproducible" and not r["approved"], r
    assert r["n_invalid"] == 3, r

def test_majority_path():
    seq = [True, False, True, True, False]
    script = [replay(MIX15, 0.4, x, True) for x in seq]
    v = FakeVerifier(script)
    r = v.pre_validate_gated(F, A, decision="majority", k_fixed=5)
    assert r["verdict"] == "approved" and r["mode"] == "sequential_majority", r

def test_confirm_can_be_disabled():
    v = FakeVerifier([replay(DEAD15, 0.0, True, True)])
    r = v.pre_validate_gated(F, A, confirm_sustained_det=False)
    assert r["mode"] == "single_gated" and v.used == 1, r


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, e)
    sys.exit(1 if fails else 0)
