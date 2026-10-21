"""纯逻辑单测（离线，无集群）：SPRT 边界/错误率 + 门控三分类 + 多数表决。
运行：python3 tests/test_sprt_gate.py （也兼容 pytest）。"""
import os
import random
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src", "harness"))
from sprt import SPRT, CONTINUE, ACCEPT_H0, ACCEPT_H1, majority  # noqa: E402
import gate  # noqa: E402


def run_stream(xs, **kw):
    s = SPRT(**kw)
    for i, x in enumerate(xs, 1):
        st = s.update(x)
        if st != CONTINUE:
            return st, i
    return CONTINUE, len(xs)


def test_sprt_clear_pass():
    st, n = run_stream([1] * 10)
    assert st == ACCEPT_H1 and n <= 6, (st, n)


def test_sprt_clear_fail():
    st, n = run_stream([0] * 10)
    assert st == ACCEPT_H0 and n <= 2, (st, n)


def test_sprt_ambiguous_abstains():
    # 6成1败的混合流在 k_max=7 内不应做出"批准"判定（保守弃权）
    st, n = run_stream([1, 1, 1, 0, 1, 1, 1])
    assert st == CONTINUE, (st, n)


def test_sprt_error_rates_monte_carlo():
    rng = random.Random(0)
    # 真 p = p0=0.5（坏动作）：误批准率应≈<=alpha（截断50步, 留50%余量）
    fa = 0
    trials = 2000
    for _ in range(trials):
        s = SPRT()
        for _ in range(50):
            st = s.update(1 if rng.random() < 0.5 else 0)
            if st != CONTINUE:
                break
        fa += 1 if st == ACCEPT_H1 else 0
    assert fa / trials <= 0.075, fa / trials
    # 真 p = 0.98（好动作）：绝大多数应被批准
    ok = 0
    for _ in range(trials):
        s = SPRT()
        st = CONTINUE
        for _ in range(50):
            st = s.update(1 if rng.random() < 0.98 else 0)
            if st != CONTINUE:
                break
        ok += 1 if st == ACCEPT_H1 else 0
    assert ok / trials >= 0.85, ok / trials


def test_majority():
    assert majority([1, 1, 0, 1, 0]) is True
    assert majority([1, 0, 0, 1, 0]) is False
    assert majority([1, 1, 0, 0]) is False  # 平票不批准（严格多数）


def test_gate_deterministic():
    codes = ["000"] * 15  # 彻底压垮且稳定
    g = gate.decide(0.0, codes, baseline=1.0)
    assert g["class"] == "deterministic", g


def test_gate_invalid_unreproduced():
    codes = ["200"] * 15  # 故障未显现
    g = gate.decide(1.0, codes, baseline=1.0)
    assert g["class"] == "invalid", g


def test_gate_nondeterministic_bursty():
    # 窗口间波动大（5个一窗：1.0 / 0.2 / 0.6）→ 非确定性
    codes = ["200"] * 5 + ["000", "000", "000", "000", "200"] + ["200", "000", "200", "000", "200"]
    sli = sum(1 for c in codes if c == "200") / len(codes)
    g = gate.decide(sli, codes, baseline=1.0)
    assert g["class"] == "nondeterministic", g
    assert g["dispersion"] >= 0.25, g


def test_gate_partial_but_stable_is_nondet():
    # 部分显现(每窗恰2成功)：窗口离散度低但未彻底压垮→仍需序贯（非确定性）
    codes = (["200", "200", "000", "000", "000"]) * 3
    g = gate.decide(0.4, codes, baseline=1.0)
    assert g["class"] == "nondeterministic", g


def test_gate_variance():
    assert gate.variance([0.0, 0.85, 1.0]) > 0.2
    assert gate.variance([0.0, 0.0, 0.0]) == 0.0
    assert gate.variance([0.5]) == 0.0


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
