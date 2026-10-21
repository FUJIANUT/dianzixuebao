#!/usr/bin/env bash
# 实验链 v2（带健康门禁）：E_losspods2 → E_cal a/b → E_sweep-r(SETTLE=48) → E6
# 用法: nohup bash ./tools/run_revision_chain2.sh > ./revision_chain2.log 2>&1 &
set -u
export PATH="$HOME/.local/bin:$PATH"
cd "$(dirname "$0")"
PY=python3
TS() { date "+%F %T"; }

health_gate() {  # 阶段门禁：frontend 探测成功率须 ≥0.9（10 次探测，最多重试 6 轮）
  local stage="$1"
  for i in 1 2 3 4 5 6; do
    ok=$(kubectl exec -n default prober -- sh -c \
      'c=0; for i in $(seq 10); do code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 8 http://frontend.canary.svc.cluster.local/); [ "$code" = "200" ] && c=$((c+1)); done; echo $c' 2>/dev/null)
    ok=${ok:-0}
    if [ "$ok" -ge 9 ]; then
      echo "[$(TS)] HEALTH_GATE_PASS($stage) ok=$ok/10"
      return 0
    fi
    echo "[$(TS)] health_gate($stage) ok=$ok/10, 清理混沌对象并重试 $i/6"
    kubectl delete networkchaos,stresschaos --all -n canary --timeout=60s >/dev/null 2>&1
    kubectl scale deploy/productcatalogservice deploy/currencyservice deploy/cartservice \
      -n canary --replicas=1 >/dev/null 2>&1
    sleep 30
  done
  echo "[$(TS)] HEALTH_GATE_FAIL($stage) —— 中止链，需人工检查集群"
  exit 9
}

echo "[$(TS)] ===== chain v2 start ====="

health_gate pre-e2b
echo "[$(TS)] ---- E_losspods2 (覆盖侧扩充: 40%/80% 两档四臂; MAXWAIT=120) ----"
MODE=e2 REPS=1 SERVICES=productcatalogservice,currencyservice \
  FAULTS=net_loss40_pods,net_loss80_pods ACTIONS=restart,rollback MAXWAIT=120 \
  OUT=../results/exp_gate_e2b.jsonl SUMMARY=../results/exp_gate_e2b_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_losspods2 rc=$?"

health_gate pre-cal-a
echo "[$(TS)] ---- E_cal a (留出集: 原两服务 x2 复现, 阈值冻结) ----"
MODE=e1 REPS=2 SERVICES=productcatalogservice,currencyservice \
  FAULTS=scale_zero,bad_image,bad_resource,net_loss30,net_loss60,net_loss90,net_delay,net_delay4,cpu_stress,net_loss_pods \
  OUT=../results/exp_cal_a.jsonl SUMMARY=../results/exp_cal_a_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_cal_a rc=$?"

health_gate pre-cal-b
echo "[$(TS)] ---- E_cal b (留出集: 新服务 cartservice x3 复现) ----"
MODE=e1 REPS=3 SERVICES=cartservice \
  FAULTS=scale_zero,bad_image,bad_resource,net_loss30,net_loss60,net_loss90,net_delay,net_delay4,cpu_stress,net_loss_pods \
  OUT=../results/exp_cal_b.jsonl SUMMARY=../results/exp_cal_b_summary.json \
  $PY exp_gate.py
echo "[$(TS)] E_cal_b rc=$?"

health_gate pre-sweep2
echo "[$(TS)] ---- E_sweep-r (真随机执行器扫描, ACTION_SETTLE=48) ----"
PSPEC="0.3:30,0.5:60,0.7:60,0.9:50" SEED=20260819 ACTION_SETTLE=48 $PY exp_sweep2.py
echo "[$(TS)] E_sweep-r rc=$?"

health_gate pre-e6
echo "[$(TS)] ---- E6 (端到端: net_loss_pods + Bernoulli flaky 修复, 三臂) ----"
SEED=20260820 ACTION_SETTLE=30 READY_WAIT=45 \
  SPEC="0.5:sprt:12,0.5:sprtp:12,0.5:single:6,0.9:sprt:7,0.9:sprtp:7,0.9:single:4" \
  $PY exp_e6.py
echo "[$(TS)] E6 rc=$?"

health_gate post-e6
echo "[$(TS)] ===== chain v2 done ====="
