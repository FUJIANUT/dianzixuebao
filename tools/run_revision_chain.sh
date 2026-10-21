#!/usr/bin/env bash
# 实验链（顺序执行）：E_time → E_sweep-r → E_cal(a/b) → E_delaypods → E6
# 用法: nohup bash ./tools/run_revision_chain.sh > ./revision_chain.log 2>&1 &
set -u
export PATH="$HOME/.local/bin:$PATH"   # kubectl/kind（非登录 shell）
cd "$(dirname "$0")"
PY=python3
TS() { date "+%F %T"; }

echo "[$(TS)] ===== chain start ====="

echo "[$(TS)] ---- E_time (分阶段耗时插桩) ----"
REPS=2 $PY exp_time.py
echo "[$(TS)] E_time rc=$?"

echo "[$(TS)] ---- E_sweep-r (真随机执行器扫描) ----"
PSPEC="0.3:30,0.5:60,0.7:60,0.9:50" SEED=20260819 $PY exp_sweep2.py
echo "[$(TS)] E_sweep-r rc=$?"

echo "[$(TS)] ---- E_cal a (留出集: 原两服务 x2 复现, 阈值冻结) ----"
MODE=e1 REPS=2 SERVICES=productcatalogservice,currencyservice \
  FAULTS=scale_zero,bad_image,bad_resource,net_loss30,net_loss60,net_loss90,net_delay,net_delay4,cpu_stress,net_loss_pods \
  OUT=../results/exp_cal_a.jsonl SUMMARY=../results/exp_cal_a_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_cal_a rc=$?"

echo "[$(TS)] ---- E_cal b (留出集: 新服务 cartservice x3 复现) ----"
MODE=e1 REPS=3 SERVICES=cartservice \
  FAULTS=scale_zero,bad_image,bad_resource,net_loss30,net_loss60,net_loss90,net_delay,net_delay4,cpu_stress,net_loss_pods \
  OUT=../results/exp_cal_b.jsonl SUMMARY=../results/exp_cal_b_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_cal_b rc=$?"

echo "[$(TS)] ---- E_losspods2 (覆盖侧扩充: net_loss_pods 40%/80% 两档四臂; MAXWAIT=120 吸收 gRPC 重连尾) ----"
MODE=e2 REPS=1 SERVICES=productcatalogservice,currencyservice \
  FAULTS=net_loss40_pods,net_loss80_pods ACTIONS=restart,rollback MAXWAIT=120 \
  OUT=../results/exp_gate_e2b.jsonl SUMMARY=../results/exp_gate_e2b_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_losspods2 rc=$?"

echo "[$(TS)] ---- E6 (端到端: net_loss_pods + Bernoulli flaky 修复, 三臂) ----"
SEED=20260820 ACTION_SETTLE=30 READY_WAIT=45 \
  SPEC="0.5:sprt:12,0.5:sprtp:12,0.5:single:6,0.9:sprt:7,0.9:sprtp:7,0.9:single:4" \
  $PY exp_e6.py
echo "[$(TS)] E6 rc=$?"

echo "[$(TS)] ===== chain done ====="
