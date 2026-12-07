#!/usr/bin/env bash
# PolySports 存活看门狗（配 polysports-watchdog.timer 每分钟调用）
#
# 解决什么问题：本项目的静态页面由 Nginx 直接托管，而后端 API 是独立进程。
# 一旦 API 被停掉（例如发版脚本先 stop 再 build），首页仍然返回 200，只有
# /api/* 全部失败——表现为"页面能打开但登录转圈/白屏"，且从外部很难立刻
# 看出来。本脚本每分钟探活一次，仅在服务不可用时拉起。
#
# 刻意不使用 restart：避免打断正在进行中的部署（部署脚本自己会重启服务）。
# 部署期间持有 /run/lock/polysports-deploy.lock，此时本脚本直接让路。

set -uo pipefail

BACKEND=${POLYSPORTS_BACKEND:-http://127.0.0.1:8000/api/v1/health/live}
LOCK_FILE=/run/lock/polysports-deploy.lock

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# 部署进行中：全程持有锁，避免与发版并发冲突
exec 9>"$LOCK_FILE"
if ! flock -n 9 2>/dev/null; then
  exit 0
fi

changed=0

# 1. 后端 API
code=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BACKEND" 2>/dev/null || echo 000)
if [ "$code" != "200" ]; then
  state=$(systemctl is-active polysports-api.service 2>/dev/null || true)
  if [ "$state" = "active" ]; then
    sleep 5
    code=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BACKEND" 2>/dev/null || echo 000)
    if [ "$code" != "200" ]; then
      log "后端探针连续失败 HTTP=$code state=$state，尝试重启"
      systemctl restart polysports-api.service
      sleep 5
      code=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BACKEND" 2>/dev/null || echo 000)
      log "重启后探针 HTTP=$code"
      changed=1
    fi
  else
    log "后端探针 HTTP=$code state=$state，尝试拉起"
    systemctl start polysports-api.service
    sleep 5
    code=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BACKEND" 2>/dev/null || echo 000)
    log "拉起后探针 HTTP=$code"
    changed=1
  fi
fi

# 2. worker 跟随检查
if ! systemctl is-active --quiet polysports-worker.service; then
  log "worker 未运行，尝试拉起"
  systemctl start polysports-worker.service
  changed=1
fi

# 3. nginx
if ! systemctl is-active --quiet nginx.service; then
  log "nginx 未运行，尝试拉起"
  systemctl start nginx.service
  changed=1
fi

[ "$changed" = "1" ] && log "看门狗已介入"
exit 0
