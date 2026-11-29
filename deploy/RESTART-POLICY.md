# `polysports-api.service` 重启策略说明

- **适用范围**：PolySports 生产环境（Ubuntu 24.04 / systemd 255）
- **涉及单元**：`polysports-api.service`
- **配置文件**：`/etc/systemd/system/polysports-api.service.d/restart-always.conf`
- **状态**：已在生产服务器上生效并实测验证

---

## 一、为什么需要这份配置

网站前端静态页面由 Nginx 直接托管，后端 API 是独立进程，监听 `127.0.0.1:8000`。一旦 API 进程退出，首页仍然返回 `200`，但所有 `/api/*` 请求都会失败——用户侧表现为页面能打开、登录转圈、或完全白屏。

原始单元文件的策略是：

```ini
Restart=on-failure
RestartSec=5
```

它足以覆盖大部分崩溃场景，但有一个缺口：进程以退出码 `0` 正常退出时，systemd 视为“任务已完成”，不再拉起。对常驻服务而言，退出码 `0` 往往意味着非预期的自行终止（依赖库触发 `sys.exit(0)`、内部优雅关闭逻辑被误触发、Uvicorn 收到意外 `SIGTERM`/`SIGINT` 等），这种场景恰恰需要重启。

---

## 二、drop-in 的加载机制

systemd 加载单元时按以下顺序叠加，后者覆盖前者的同名键：

```text
1. /lib/systemd/system/<unit>.service              软件包原始文件
2. /etc/systemd/system/<unit>.service              管理员完整替代文件
3. /etc/systemd/system/<unit>.service.d/*.conf     drop-in 增量片段   ← 本方案
```

覆盖粒度是**单个键**，而不是整个文件。drop-in 里写了的键会覆盖基础文件，没写的键继续沿用基础 unit 的取值。

验证方式：

```bash
systemctl cat polysports-api                               # 查看拼接后的完整配置
systemctl show polysports-api -p Restart -p DropInPaths    # 查看最终生效值
```

---

## 三、配置内容

- **文件路径**：`/etc/systemd/system/polysports-api.service.d/restart-always.conf`
- **权限**：`0644`，所有者 `root:root`

```ini
[Unit]
# 60 秒窗口内，启动次数达到 10 次即停止重试并置为 failed
StartLimitIntervalSec=60
StartLimitBurst=10

[Service]
Restart=always
```

> **版本注意**：在 systemd 255（Ubuntu 24.04）中，`StartLimitIntervalSec` 与 `StartLimitBurst` 必须写在 `[Unit]` 段；若误写在 `[Service]` 段会被忽略并产生 `Unknown key` 告警。

### 生效后的完整取值

| 参数 | 值 | 来源 |
|---|---|---|
| `Restart` | `always` | drop-in 覆盖 |
| `RestartUSec` | `5s` | 基础 unit 的 `RestartSec=5` |
| `StartLimitIntervalUSec` | `1min` | drop-in |
| `StartLimitBurst` | `10` | drop-in |
| `TimeoutStopUSec` | `30s` | 基础 unit 的 `TimeoutStopSec=30` |

---

## 四、`Restart=always` 与 `on-failure` 的行为差异

| 退出方式 | `on-failure` | `always` |
|---|---|---|
| 非零退出码（异常、`exit 1`） | 重启 | 重启 |
| 被信号杀死（`SIGKILL` / `SIGSEGV` / OOM Killer） | 重启 | 重启 |
| 退出码 `0`（正常退出 / 收到 `SIGTERM` 自退） | 不重启 | **重启** |
| 启动超时 | 重启 | 重启 |
| `systemctl stop` 主动停止 | 不重启 | 不重启 |

差异主要体现在“退出码 `0`（含非 systemd 发起的优雅终止信号）”这一行。

> **重要边界**：最后一行是严格的边界。`systemctl stop` 属于人为主动停止，`Restart=` 取任何值都不会把它拉起。因此本配置不能替代修复发版脚本的停服窗口问题，那件事由 `deploy/scripts/deploy.sh` 解决。

---

## 五、为什么必须配置 `StartLimitBurst`

`Restart=always` 如果不设启动频率上限，有一个隐患：当服务处于“启动即退出”状态时（迁移失败、配置错误、端口被占用、凭据缺失、Combo 单实例咨询锁冲突），systemd 会按 `RestartSec=5` 每 5 秒重试一次，无限循环。后果是：

- `journalctl` 输出过多，真正的错误信息被淹没
- 服务在 `activating` 与 `failed` 之间来回跳，`systemctl --failed` 可能始终为空，反而掩盖了故障
- 无谓消耗 CPU 与数据库连接

配置限速后，10 次重试（约 50 秒）后服务停在 `failed`（`Result=start-limit-hit`）状态，明确暴露问题，`systemctl --failed` 与看门狗都能立即发现。

重试计数会在服务稳定运行、`StartLimitIntervalSec` 窗口滑过后自动归零，所以偶发的一次崩溃不会累积到上限。

---

## 六、故障恢复时间线（实测数据）

向服务发送 `SIGKILL` 模拟崩溃后的 `journal` 记录：

```text
13:31:51  Main process exited, code=killed, status=9/KILL
13:31:56  Scheduled restart job, restart counter is at 1.      ← RestartSec=5 生效
13:31:56  Started polysports-api.service
13:32:00  Application startup complete.                        ← uvicorn 启动耗时约 4 秒
```

`NRestarts` 从 `0` 变为 `1`，`MainPID` 从 `42652` 变为 `97074`。端到端恢复约 9 秒，无需人工干预。

---

## 七、为什么用 drop-in 而不是改原始文件

| 方式 | 后果 |
|---|---|
| 直接改 `/etc/systemd/system/polysports-api.service` | 下次部署执行 `install` 覆盖 unit 时，修改会被静默覆盖 |
| 改仓库内 `deploy/systemd/polysports-api.service` | 属宿主机部署策略而非应用定义，混入代码库不合适；且可能与上游改动冲突 |
| **drop-in（本方案）** | 与原始 unit 解耦，`git pull` 与重新 `install` 均不影响；优先级更高，始终生效 |

代价：该文件不在 systemd 单元模板自动拷贝范围内，重装系统或迁移服务器时需要按下一节重建。

---

## 八、运维操作

### 创建 / 重建

```bash
sudo install -d -m 0755 /etc/systemd/system/polysports-api.service.d
sudo tee /etc/systemd/system/polysports-api.service.d/restart-always.conf > /dev/null <<'EOF'
[Unit]
StartLimitIntervalSec=60
StartLimitBurst=10

[Service]
Restart=always
EOF
sudo chmod 0644 /etc/systemd/system/polysports-api.service.d/restart-always.conf
sudo systemctl daemon-reload
```

### 验证

```bash
systemctl show polysports-api -p Restart -p RestartUSec -p StartLimitBurst
systemctl show polysports-api -p DropInPaths
```

预期输出：`Restart=always`、`RestartUSec=5s`、`StartLimitBurst=10`，且 `DropInPaths` 中包含该文件路径。

### 触发 `start-limit-hit` 后的手工恢复

如果因配置/数据库故障触发了 10 次上限停在 `failed`，人工修复根因后若想在 60 秒冷却窗口内立即拉起，需先清零失败计数器：

```bash
sudo systemctl reset-failed polysports-api.service
sudo systemctl start polysports-api.service
```

### 回滚

```bash
sudo rm /etc/systemd/system/polysports-api.service.d/restart-always.conf
sudo systemctl daemon-reload
```

删除后立即恢复为基础 unit 的 `Restart=on-failure`，无需重启服务。

---

## 九、与其他防护机制及依赖链的关系

### 1. 三层互补自愈机制

当前共有三层互补机制，各自覆盖不同场景，不可相互替代：

| 层 | 机制 | 覆盖场景 | 恢复时间 |
|---|---|---|---|
| 1. systemd | `Restart=always` + `RestartSec=5` | 进程崩溃、OOM、信号杀死、退出码 `0` 非预期自退 | 约 5～9 秒 |
| 2. 看门狗 | `polysports-watchdog.timer`，每分钟探 `health/live`，失败则 `start` | 服务被人为 `stop`、systemd 重试超限放弃、或进程存活但偶发未启动 | 常规 ≤ 60 秒（卡在限流窗口末尾时约 70 秒） |
| 3. 部署脚本 | `deploy.sh`，构建前置 + 原子切换 + `restart` + 失败回滚 | 发版导致的停服窗口与坏产物上线 | 停服窗口约 4～6 秒 |

- 第 1 层管不了 `systemctl stop`（人为停止）。
- 第 2 层只做 `systemctl start` 而不做 `restart`：
  - 一方面避免打断进行中的部署（检测到 `/run/lock/polysports-deploy.lock` 时主动让路）；
  - **边界提示**：若进程仍在运行（`active`）但假死卡住（端口超时返回 `000`），`systemctl start` 对已处于 `active (running)` 的单元是幂等空操作（no-op），不会强杀重拉——若未来遇到事件循环死锁类假死，需人工 `systemctl restart` 或结合 `WatchdogSec` 扩展。
- 第 3 层只处理发版那一刻。

### 2. 上下游单元联动注意事项

- **与 `polysports-migrate.service` 的硬依赖**：`polysports-api.service` 声明了 `Requires=polysports-migrate.service`。执行 `deploy.sh` 第 7 步 `systemctl restart polysports-migrate.service` 时，systemd 会按依赖图把下游 `polysports-api` 一并联动重启或挂起等待迁移完成；若迁移失败，API 会被连带阻断（`Condition/Dependency failed`），此时 `Restart=always` 不会盲目绕过失败的迁移强行启动旧表结构。
- **Combo 单进程数据库咨询锁**：当开启 `POLYSPORTS_COMBO_EXECUTION_ENABLED=true` 时，API 启动阶段会获取 PostgreSQL 会话级咨询锁 `pg_try_advisory_lock(hashtext('polysports-combo-api'))`。旧进程异常退出后若 TCP 连接已被本机内核回收，PostgreSQL 会在微秒级释放该锁，5 秒后的 `RestartSec=5` 重启不会撞锁；切勿人为在宿主机外再手工裸跑第二个 `uvicorn backend.main:app` 实例，否则后启动者会因拿不到锁连续退出并触发 `StartLimitBurst`。
- **`polysports-worker.service` 的对称性**：Worker 当前保持基础单元的 `Restart=on-failure` + `RestartSec=5` + `TimeoutStopSec=180`（留足长同步任务收尾时间），并由 `watchdog.sh` 每分钟检查 `is-active` 兜底。如后续希望防御 Worker 因第三方库调用 `sys.exit(0)` 静默停摆，可参照本文为 `/etc/systemd/system/polysports-worker.service.d/restart-always.conf` 配置相同的 drop-in。

---

## 十、历史背景

本配置源于一次真实故障：发版脚本按旧流程执行“先停服 → `git pull` → `uv sync` / `npm ci` / `npm run build` → 最后启动”，构建耗时占据了整个停服窗口，实测两次分别为 96 秒与 60 秒。期间 Nginx 对 `/api/` 的转发全部返回 `connect() failed (111)`。

当时的 `NRestarts=0` 恰好印证：服务从未崩溃，只是被人为停止，所以仅靠 `Restart=` 策略无法避免该故障。根本修复是 `deploy/scripts/deploy.sh` 把构建移到停服之前完成，配合本 drop-in 与看门狗形成多层保障。
