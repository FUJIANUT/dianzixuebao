"""Wald 序贯概率比检验(SPRT)——修复动作前置验证的序贯判定内核（纯逻辑零依赖）。
对每次金丝雀"复现故障→施加动作→测恢复"的二值结果 X_i=1[恢复] 做：
  H0: p <= p0 (动作不可靠修复)   vs   H1: p >= p1 (动作可靠修复)
错误率目标：alpha=误批准上界(真 p<=p0 却接受 H1)，beta=误拒绝上界。
对数似然比(LLR)累积越过边界即停；到 k_max 仍未决 → 弃权(undecided，保守不批准)。
默认 p0=0.5, p1=0.9, alpha=0.05, beta=0.10：连续成功约 5 次批准、净失败约 2 次拒绝。
"""
from __future__ import annotations
import math

CONTINUE, ACCEPT_H1, ACCEPT_H0 = "continue", "accept_h1", "accept_h0"


class SPRT:
    def __init__(self, p0: float = 0.5, p1: float = 0.9,
                 alpha: float = 0.05, beta: float = 0.10):
        if not (0.0 < p0 < p1 < 1.0):
            raise ValueError("require 0 < p0 < p1 < 1")
        self.p0, self.p1, self.alpha, self.beta = p0, p1, alpha, beta
        self.upper = math.log((1.0 - beta) / alpha)   # LLR >= upper -> accept H1(批准)
        self.lower = math.log(beta / (1.0 - alpha))   # LLR <= lower -> accept H0(拒绝)
        self.llr_success = math.log(p1 / p0)
        self.llr_failure = math.log((1.0 - p1) / (1.0 - p0))
        self.llr = 0.0
        self.n = 0
        self.successes = 0

    def update(self, x) -> str:
        """喂入一次复现结果，返回 continue / accept_h1 / accept_h0。"""
        x = 1 if x else 0
        self.n += 1
        self.successes += x
        self.llr += self.llr_success if x else self.llr_failure
        if self.llr >= self.upper:
            return ACCEPT_H1
        if self.llr <= self.lower:
            return ACCEPT_H0
        return CONTINUE

    def state(self) -> dict:
        return {"n": self.n, "successes": self.successes, "llr": round(self.llr, 4),
                "upper": round(self.upper, 4), "lower": round(self.lower, 4),
                "p0": self.p0, "p1": self.p1, "alpha": self.alpha, "beta": self.beta}


def majority(xs, k: int | None = None) -> bool:
    """固定 k 次多数表决（SPRT 的退化对照臂）。严格多数才批准。"""
    xs = [1 if x else 0 for x in xs]
    k = k or len(xs)
    return sum(xs[:k]) * 2 > k
