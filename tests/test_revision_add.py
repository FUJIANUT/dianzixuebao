"""新增功能单测：flaky 执行器、固定样本检验设计、runs 检验、confirm_pinned_det 分支。"""
import os
import sys

HERE = os.path.dirname(__file__)
for p in ("eval", "harness"):
    sys.path.insert(0, os.path.join(HERE, "..", "src", p))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import actions                                    # noqa: E402
from exp_sweep2 import (design_fixed_test, runs_test, lag1_autocorr,   # noqa: E402
                        replay_verdicts_sprt, replay_verdicts_blocks)


def test_flaky_seed_reproducible():
    actions.flaky_seed(42)
    seq1 = [actions._flaky_rng.random() < 0.5 for _ in range(20)]
    actions.flaky_seed(42)
    seq2 = [actions._flaky_rng.random() < 0.5 for _ in range(20)]
    assert seq1 == seq2
    assert 0 < sum(seq1) < 20


def test_flaky_log_records():
    actions.flaky_seed(7)
    # 不真正执行 kubectl：p=0 恒空操作
    for _ in range(5):
        actions.apply("flaky_restart", "svc", "ns", p=0.0)
    assert len(actions.FLAKY_LOG) == 5
    assert all(not e["did_fix"] for e in actions.FLAKY_LOG)


def test_fixed_test_design():
    n, k, a, b = design_fixed_test(0.5, 0.9, 0.05, 0.10)
    assert (n, k) == (11, 9)
    assert a <= 0.05 and b <= 0.10


def test_runs_test_extremes():
    # 完全交替序列 -> runs 数远超期望，z 显著为正
    xs = [0, 1] * 20
    runs, z, pv = runs_test(xs)
    assert runs == 40 and z > 3 and pv < 0.01
    # 全同序列（单一类别）安全返回
    assert runs_test([1] * 10)[2] == 1.0


def test_lag1_autocorr_range():
    assert lag1_autocorr([0, 1] * 20) < -0.8
    assert abs(lag1_autocorr([1, 1, 0, 1, 0, 0, 1, 0, 1, 1])) <= 1.0


def test_sprt_partition_verdicts():
    # 5 连胜 -> 一回合批准；2 连败 -> 一回合拒绝
    vs = replay_verdicts_sprt([1, 1, 1, 1, 1, 0, 0])
    assert vs[0]["verdict"] == "approve" and vs[0]["n"] == 5
    assert vs[1]["verdict"] == "reject" and vs[1]["n"] == 2


def test_block_partition_fixed():
    vs = replay_verdicts_blocks([1] * 11 + [0] * 11, 11, 9)
    assert [v["verdict"] for v in vs] == ["approve", "reject"]


def test_confirm_pinned_flag_plumbed():
    import inspect
    from canary_verifier import CanaryVerifier
    sig = inspect.signature(CanaryVerifier.pre_validate_gated)
    assert "confirm_pinned_det" in sig.parameters
    assert sig.parameters["confirm_pinned_det"].default is False
