#!/usr/bin/env bash
# PolySports 生产部署脚本
#
# 为什么需要它：手工按 DEPLOY.md 的旧流程操作时，"先停服 → 再 git pull →
# 再 uv sync / npm ci / npm run build → 最后启动"这一顺序会把后端停服窗口
# 拉长到整个构建耗时（实测 60~96 秒），期间 Nginx 对 /api/ 的转发全部
# connect() failed (111)，表现为网站打不开或登录卡住。
#
# 本脚本的约束：
#   1) 构建在停服之前完成，停服窗口只覆盖"产物切换 + 重启服务"（数秒）
#   2) set -Eeuo pipefail + 发版锁：任一步失败立即中止，不会半截上线
#   3) 健康检查走真实入口（域名 + TLS + 静态资源 + 真实接口），失败自动回滚
#
# 用法:
#   sudo deploy.sh            # 完整部署
#   sudo deploy.sh check      # 只做健康检查，不改动任何东西
#   sudo deploy.sh build      # 只备份+拉码+构建，不停服不切换
#
# 可选环境变量:
#   POLYSPORTS_DOMAIN=... 健康检查用的域名；默认从 /etc/nginx/sites-available/polysports
#                         的 server_name 自动读取
#   SKIP_BACKUP=1         跳过数据库备份
#   SKIP_BUILD=1          跳过 uv sync 与前端构建（仅切配置+重启）
#   ALLOW_DIRTY=1         允许工作区有未提交改动
#   AUTO_GIT_ROLLBACK=1   失败时用 git reset --hard 回退代码（默认关闭）
#
# 注意：本脚本假定 systemd 单元已按 DEPLOY.md 第 3 节安装到 /etc/systemd/system/。

set -Eeuo pipefail

REPO_DIR=${POLYSPORTS_REPO_DIR:-/opt/polysports-src}
if [ -d "$REPO_DIR/polysports/.git" ]; then
  REPO_DIR="$REPO_DIR/polysports"
  APP_DIR="$REPO_DIR"
elif [ -d "$REPO_DIR/polysports" ]; then
  APP_DIR="$REPO_DIR/polysports"
else
  APP_DIR="$REPO_DIR"
fi
FRONTEND_DIR=$APP_DIR/frontend
DIST_LIVE=$FRONTEND_DIR/dist
BUILD_ROOT=${POLYSPORTS_BUILD_ROOT:-/opt/polysports-build}
DIST_NEXT=$BUILD_ROOT/dist-next
DIST_OLD=$BUILD_ROOT/dist-old
NGINX_SITE=/etc/nginx/sites-available/polysports
NGINX_TEMPLATE=$APP_DIR/deploy/nginx/polysports.conf
UV_BIN=/opt/polysports-tools/bin/uv
NODE_BIN_DIR=/opt/polysports-node/bin
LOCK_FILE=/run/lock/polysports-deploy.lock
TS=$(date -u +%Y%m%dT%H%M%SZ)

# 域名不在仓库里硬编码：默认从已安装的 Nginx 站点配置读取
DOMAIN=${POLYSPORTS_DOMAIN:-}
if [ -z "$DOMAIN" ] && [ -r "$NGINX_SITE" ]; then
  DOMAIN=$(awk '/^[[:space:]]*server_name/ {print $2; exit}' "$NGINX_SITE" 2>/dev/null | tr -d ';')
fi
BASE_URL=https://$DOMAIN

PREV_HEAD=""
NEW_HEAD=""
NGINX_BACKUP=""
DIST_SWAPPED=0
SERVICES_TOUCHED=0
ROLLING_BACK=0

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

require_root() { [ "$(id -u)" -eq 0 ] || die "请用 root 或 sudo 运行"; }
validate_domain() {
  [ -n "$DOMAIN" ] || die "无法确定域名，请设置 POLYSPORTS_DOMAIN"
  [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "域名格式无效：$DOMAIN"
}

# ---------------------------------------------------------------- 健康检查
http_code() { curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$@" 2>/dev/null || echo 000; }

check_health() {
  local tries=${1:-12} i code body assets asset ac ok

  for i in $(seq 1 "$tries"); do
    ok=1
    # 1. 首页：走真实域名 + TLS
    code=$(http_code "$BASE_URL/")
    [ "$code" = "200" ] || { ok=0; log "  首页 HTTP $code"; }

    if [ "$ok" = "1" ]; then
      body=$(curl -sS --max-time 10 "$BASE_URL/" 2>/dev/null || true)
      # 2. 前端产物完整性：index.html 引用的每个 /assets/* 必须真的 200。
      #    dist/ 被 nginx 直接作为 root，构建中断会留下"首页 200 但 JS 404"
      #    的白屏状态，仅探测 /health/live 无法发现。
      assets=$(printf '%s' "$body" | grep -o '/assets/[A-Za-z0-9._-]*' | sort -u || true)
      if [ -z "$assets" ]; then
        ok=0; log "  首页未发现 /assets/ 引用（疑似空壳页面）"
      else
        for asset in $assets; do
          ac=$(http_code "$BASE_URL$asset")
          [ "$ac" = "200" ] || { ok=0; log "  静态资源 $asset => $ac"; }
        done
      fi
    fi

    # 3. 真实接口：health/live 只能证明进程活着，csrf 才是前端启动必经路径
    if [ "$ok" = "1" ]; then
      for path in /api/v1/health/live /api/v1/auth/csrf; do
        ac=$(http_code "$BASE_URL$path")
        [ "$ac" = "200" ] || { ok=0; log "  接口 $path => $ac"; }
      done
    fi

    [ "$ok" = "1" ] && { log "健康检查通过"; return 0; }
    [ "$i" -lt "$tries" ] && sleep 3
  done

  log "健康检查失败"
  return 1
}

# --------------------------------------------------------------- 重启服务
# 必须"先 worker 后 api"，且分成两条独立命令：
#   systemctl restart A B 会把两个单元当作一批作业交给 systemd 处理，叠加
#   polysports-api 的 Requires=polysports-migrate.service 依赖链重算，实测
#   会让 api 在同一秒内被 stop/start 两次，白白拉长停服窗口。
# 另：这里用 restart 而非 stop+start。systemctl stop 属于人为主动停止，
#   Restart=on-failure/always 都不会把它拉起来，一旦中间某步失败，服务会
#   长期停留在 stopped 状态（这正是本脚本要避免的故障模式）。
restart_services() {
  systemctl restart polysports-worker.service
  systemctl restart polysports-api.service
}

# ------------------------------------------------------------------- 回滚
rollback() {
  # 回滚过程中任何失败都不应再次触发 ERR 陷阱（避免递归）
  set +e
  ROLLING_BACK=1
  log "===== 开始回滚 ====="

  if [ "$DIST_SWAPPED" = "1" ] && [ -d "$DIST_OLD" ]; then
    log "恢复上一版前端产物"
    rm -rf "$DIST_LIVE"
    mv "$DIST_OLD" "$DIST_LIVE"
  fi

  if [ -n "$NGINX_BACKUP" ] && [ -f "$NGINX_BACKUP" ]; then
    log "恢复 nginx 配置：$NGINX_BACKUP"
    cp -a "$NGINX_BACKUP" "$NGINX_SITE"
    if nginx -t >/dev/null 2>&1; then
      systemctl reload nginx
    else
      log "WARN: 恢复后的 nginx 配置仍然无效，请人工介入"
    fi
  fi

  if [ "${AUTO_GIT_ROLLBACK:-0}" = "1" ] && [ -n "$PREV_HEAD" ]; then
    log "回退代码到 $PREV_HEAD"
    git -C "$REPO_DIR" reset --hard "$PREV_HEAD" || log "WARN: git 回退失败"
  fi

  if [ "$SERVICES_TOUCHED" = "1" ]; then
    log "重启服务"
    systemctl restart polysports-migrate.service
    restart_services
  fi

  log "===== 回滚结束，请用 'systemctl status polysports-api' 确认 ====="
}

on_error() {
  local rc=$1 line=$2
  [ "$ROLLING_BACK" = "1" ] && return 0
  log "!!!!! 部署失败 exit=$rc line=$line，触发回滚 !!!!!"
  rollback
  exit "$rc"
}
trap 'on_error $? $LINENO' ERR

# ===================================================================== 主流程
MODE=${1:-deploy}

if [ "$MODE" = "check" ]; then
  validate_domain
  check_health 1
  exit $?
fi

require_root
validate_domain
[ -d "$APP_DIR" ] || die "找不到 $APP_DIR"
[ -x "$UV_BIN" ] || die "找不到 $UV_BIN"

exec 9>"$LOCK_FILE"
flock -n 9 || die "已有一个部署在运行（$LOCK_FILE），本次退出"

mkdir -p "$BUILD_ROOT"

log "===== 部署开始 mode=$MODE domain=$DOMAIN ts=$TS ====="

# ---- 0. 前置检查 ------------------------------------------------------
cd "$REPO_DIR"
PREV_HEAD=$(git rev-parse HEAD)
log "当前 HEAD: $PREV_HEAD"

if [ -z "$(git status --porcelain)" ]; then
  log "工作区干净"
else
  [ "${ALLOW_DIRTY:-0}" = "1" ] || die "工作区有未提交改动，先处理或用 ALLOW_DIRTY=1 覆盖"
  log "WARN: 工作区有改动（ALLOW_DIRTY=1 已放行）"
fi

# ---- 1. 数据库备份（任何改动之前） ------------------------------------
if [ "${SKIP_BACKUP:-0}" = "1" ]; then
  log "SKIP_BACKUP=1，跳过备份"
else
  log "执行数据库备份"
  systemctl start polysports-backup.service
  result=$(systemctl show polysports-backup.service -p Result --value)
  [ "$result" = "success" ] || die "备份失败（Result=$result），中止部署"
  log "备份成功"
fi

# ---- 2. 拉取代码 ------------------------------------------------------
log "拉取 origin/main"
git fetch --prune origin main
git merge --ff-only origin/main
NEW_HEAD=$(git rev-parse HEAD)
log "HEAD 更新: $PREV_HEAD -> $NEW_HEAD"

# ---- 3. 后端依赖 ------------------------------------------------------
if [ "${SKIP_BUILD:-0}" = "1" ]; then
  log "SKIP_BUILD=1，跳过构建"
else
  log "同步后端依赖"
  "$UV_BIN" sync --locked --no-dev --python /usr/bin/python3.12 --directory "$APP_DIR"

  # ---- 4. 前端构建到独立目录（不碰线上 dist） ------------------------
  # 用显式二进制，避免通过 package.json 的 "vue-tsc --noEmit && vite build"
  # 透传参数（npm run <script> -- 追加参数位置不可靠）。
  # dist/ 被 .gitignore 排除，所以这一步不可省略，否则页面仍是旧版本。
  export PATH="$NODE_BIN_DIR:$PATH"
  cd "$FRONTEND_DIR"
  log "安装前端依赖"
  npm ci --include=dev

  log "前端类型检查"
  ./node_modules/.bin/vue-tsc --noEmit

  log "构建前端 -> $DIST_NEXT"
  rm -rf "$DIST_NEXT"
  ./node_modules/.bin/vite build --outDir "$DIST_NEXT" --emptyOutDir

  # ---- 5. 新产物自检 --------------------------------------------------
  [ -f "$DIST_NEXT/index.html" ] || die "构建产物缺少 index.html"
  missing=0
  while read -r a; do
    [ -z "$a" ] && continue
    [ -f "$DIST_NEXT$a" ] || { log "产物缺失: $a"; missing=1; }
  done < <(grep -o '/assets/[A-Za-z0-9._-]*' "$DIST_NEXT/index.html" | sort -u)
  [ "$missing" = "0" ] || die "构建产物不完整"
  log "新产物自检通过"
fi

[ "$MODE" = "build" ] && { log "mode=build 结束，未切换线上"; exit 0; }

# ---- 6. Nginx 配置（带时间戳备份 + 校验失败自动还原） ----------------
# 模板里的 sports.example.com 只是占位符，安装后必须替换为真实域名。
# 校验失败时坏配置不能留在磁盘：否则下次 nginx 重启或 certbot reload
# 会把一次发版失误变成一颗定时炸弹。
log "更新 nginx 配置"
NGINX_BACKUP="/etc/nginx/sites-available/polysports.bak.$TS"
cp -a "$NGINX_SITE" "$NGINX_BACKUP"
install -m 0644 "$NGINX_TEMPLATE" "$NGINX_SITE"
sed -i "s/sports\.example\.com/$DOMAIN/g" "$NGINX_SITE"

if ! nginx_out=$(nginx -t 2>&1); then
  printf '%s\n' "$nginx_out"
  cp -a "$NGINX_BACKUP" "$NGINX_SITE"
  NGINX_BACKUP=""
  die "nginx 配置校验失败，已自动还原旧配置（未 reload，线上不受影响）"
fi
systemctl reload nginx
log "nginx 已 reload"

# ---- 7. 数据库迁移 ----------------------------------------------------
# 必须用 restart：start 对已 active(exited) 的 oneshot 是 no-op。
# 且 polysports-api 依赖 polysports-migrate，迁移失败时 API 起不来，
# 所以这里必须显式校验 Result，不能只看 systemctl 的退出码。
log "执行数据库迁移"
systemctl restart polysports-migrate.service
[ "$(systemctl show polysports-migrate.service -p Result --value)" = "success" ] \
  || die "数据库迁移失败"

# ---- 8. 切换期（最小停服窗口） ----------------------------------------
SERVICES_TOUCHED=1
SWAP_START=$(date +%s)

if [ "${SKIP_BUILD:-0}" != "1" ]; then
  # 静态资源先切换：nginx 直接读目录，无需停服
  rm -rf "$DIST_OLD"
  if [ -d "$DIST_LIVE" ]; then
    mv "$DIST_LIVE" "$DIST_OLD"
    DIST_SWAPPED=1
  else
    mkdir -p "$DIST_OLD"
  fi
  mv "$DIST_NEXT" "$DIST_LIVE"
  DIST_SWAPPED=1
  log "前端产物已原子切换"
fi

# 先 worker 后 api，两条独立命令（见 restart_services 注释）
restart_services
log "服务已在新代码上启动（停服 $(($(date +%s) - SWAP_START))s）"

# ---- 9. 真实入口健康检查 ---------------------------------------------
if ! check_health 12; then
  die "健康检查未通过"
fi

# ---- 10. 收尾 ---------------------------------------------------------
trap - ERR
rm -rf "$DIST_NEXT"
rm -rf "$DIST_OLD"
log "===== 部署成功 $PREV_HEAD -> $NEW_HEAD ====="
log "回滚 nginx 配置可用: cp -a $NGINX_BACKUP $NGINX_SITE"
