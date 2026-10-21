"""确定性门控：从故障复现期的 SLI 探针码流判定故障是否"彻底且稳定"地显现。
门控统计量全部来自单次复现已采集的探针样本——零额外探测成本。
三分类：
  invalid          故障未有效复现（故障态 SLI 与恢复阈值不可区分）→ 本次复现不可用于判定
  deterministic    彻底压垮且窗口间零散度 → 单次复现即可信（快路径，成本与原验证器相同）
  nondeterministic 介于其间（部分/波动显现）→ 需注入保持下的序贯重复判定
"""
from __future__ import annotations


def to_bits(codes) -> list:
    """探针码流 -> 0/1 序列（兼容 "200"/"000" 字符串码与 0/1 整数）。"""
    out = []
    for c in codes or []:
        if isinstance(c, str):
            out.append(1 if c == "200" else 0)
        else:
            out.append(1 if c else 0)
    return out


def window_rates(codes, win: int = 5) -> list:
    """按时间序把探针样本切成宽 win 的小窗，返回各窗成功率（不足半窗的尾部丢弃）。"""
    xs = to_bits(codes)
    rates = []
    for i in range(0, len(xs), win):
        chunk = xs[i:i + win]
        if len(chunk) >= max(2, win // 2):
            rates.append(sum(chunk) / len(chunk))
    return rates


def dispersion(rates) -> float:
    """窗口成功率极差（max-min）∈[0,1]：故障显现的窗内波动度。"""
    rates = list(rates)
    return (max(rates) - min(rates)) if rates else 0.0


def decide(sli_faulted: float, codes, baseline: float = 1.0,
           recover_threshold: float = 0.9, manifest_margin: float = 0.8,
           det_sli: float = 0.05, disp_th: float = 0.25, win: int = 5) -> dict:
    """门控判定。
    invalid:       rel_faulted > recover_threshold*manifest_margin（故障态与"恢复"判据不可区分）
    deterministic: rel_faulted <= det_sli 且窗口极差 <= disp_th（彻底且稳定压垮）
    nondeterministic: 其余（部分显现或窗口间波动）
    """
    rel = (sli_faulted / baseline) if baseline else 0.0
    rates = window_rates(codes, win)
    disp = dispersion(rates)
    if rel > recover_threshold * manifest_margin:
        cls = "invalid"
    elif rel <= det_sli and disp <= disp_th:
        cls = "deterministic"
    else:
        cls = "nondeterministic"
    return {"class": cls, "rel_faulted": round(rel, 3), "dispersion": round(disp, 3),
            "window_rates": [round(r, 2) for r in rates],
            "thresholds": {"manifest": round(recover_threshold * manifest_margin, 3),
                           "det_sli": det_sli, "disp_th": disp_th, "win": win}}


def variance(values) -> float:
    """跨复现样本方差（n-1 无偏；n<2 返回 0）——论文中的复现稳定性度量 sigma^2。"""
    vals = list(values)
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    return sum((v - m) ** 2 for v in vals) / (n - 1)
