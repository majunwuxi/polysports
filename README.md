# PolySports

PolySports 是一个面向个人自托管的 **Polymarket 体育赛事（足球 & NBA）交易与复盘工作台**。  
它帮你把“找比赛 → 看实时盘口 → 选腿串关/单场下单 → 平仓赎回 → 对账算盈亏”全流程收拢到一个后台里，界面全部展示真实赛程与订单数据，不显示虚构演示内容。

---

## 核心功能一览

### 1. 赛事中心（足球 / NBA）
- **自动同步赛程**：从 Polymarket 公开市场发现接口同步未来 36 小时的足球（英超、德甲、意甲、西甲、法甲、荷甲、葡超、巴甲、阿甲、MLS、欧冠、欧联、欧协联、亚冠精英等指定赛事）和 NBA 比赛，过滤掉乙级联赛与不明确的盘口。
- **中文译名与关注**：结合球队资料库自动显示中文队名与队徽，也支持管理员手动维护译名和别名；重点比赛可一键加入关注。
- **赛果绑定与核验**：通过 API-Football（足球）和 BallDontLie（NBA）绑定外部官方赛果来源，比赛结束后自动拉取比分用于胜负核对。

### 2. 快速组合下单（免点弹窗选串关）
- **单项目时间窗筛选**：在「快速组合」页选择**足球**或**NBA**，默认时间段为当前时间**下一个整点起 80 分钟**（例如 `08:25` 打开时默认为 `09:00 ~ 10:20`，北京时间 UTC+8）；修改开始时间时，结束时间自动联动为“开始时间 + 80 分钟”，手动改结束时间不会反向改动开始时间。
- **平铺盘口与每分钟刷新**：只展示该时间段内确实开放接单的比赛——足球展示**胜平负**与**大小球**，NBA 展示**胜负**与**大小球**；页面可见时每 **60 秒**自动静默刷新一次参考价格。
- **底部组合草稿栏**：点击任意选项校验后直接加入底部组合单，页面底部同时显示各腿参考价与组合参考价（由各腿页面价相乘估算，**仅供参考**），方便选完直接跳去「组合交易」下单。

### 3. 单场下单、组合交易（Combo RFQ）、平仓与赎回
- **单场限价下单**：在赛事详情打开实时盘口后进入下单面板，填写方向、限价和份额，点一次即可完成实时盘口校验、地区检查、余额/授权核对并签名提交。
- **组合交易（串关）**：支持把同一场或不同场次的多个盘口加入组合草稿，在「组合交易」页选择钱包、填写预算后一键通过官方 Combo RFQ 网关询价并成交（至少 2 条腿）。
- **一键市价平仓**：对未结算的已成交单场或组合买入仓位，可按当前买盘深度或 SELL RFQ 报价一键平仓；若比赛赛果已确认或市场已停单结算，系统会自动拦截平仓防止误操作。
- **赢家仓位赎回**：Polymarket 标记为可赎回（`REDEEMABLE`）的获胜仓位会在交易记录页高亮显示，支持按整仓一键赎回，资金直接退回 Polymarket 现金余额（pUSD）。

### 4. 顶部资产栏 & 钱包状态管理
- **顶部实时资产概览**：页面右上角用户名旁常驻显示 **钱包余额** 与 **资产总额（= 钱包余额 + 未结算投入总额）**；配置多个钱包时自动汇总显示，点击金额直接进入「钱包状态」页面。
- **钱包诊断与充值**：在「钱包状态」页可逐项诊断地区限制、交易凭证、Polygon 合约部署、余额和授权状态，并获取当前钱包的 Polygon 官方充值地址与二维码。

### 5. 交易记录、每日盈亏日历与历史导出
- **双列交易记录 & 交叉核对**：桌面端左右分栏展示「单场订单」与「组合交易」，每张卡片标题直接标注盈亏，并支持一键**核对赛果和市场结算**——同时给出「按外部比分推断」与「Polymarket 市场终态赔付」两个独立结论，一致才确认，冲突时提示人工核实。
- **每日盈亏日历**：按**北京时间 12:00 至次日 11:59** 归日，用红/黑/灰/黄直观展示每天的盈利、亏损、持平、待核实与待结算笔数，点击日期可展开足球与篮球明细。
- **历史统计与导出**：支持按运动、北京时间日期、比赛状态、钱包与订单状态筛选历史记录，并一键导出带公式注入防护的 CSV / Excel 文件。

### 6. 交易限额控制 & 后台调度
- **多维度风控限额**：在「系统管理 → 交易限额」设置单笔可用余额比例、单笔保底上限及每日/早晚时段买入额度（单场与组合共用日额度）。
- **独立 Worker 后台任务**：负责赛程同步、赛果轮询、订单/赎回对账和钱包历史活动同步；在低关注时段（北京时间 **00:00–05:00** 与 **14:00–18:30**）自动将外部同步降频至每 5 分钟一次，减少 VPS 内存与请求开销。

### 7. 只读 MCP Agent 接入
- 支持通过 `backend.agent_tools`（stdio MCP）让 Codex 等桌面助手只读查询项目赛事、组合选项、钱包余额和今日剩额，并按规则试算金额、生成预填好的网页草稿链接（最终提交仍在网页完成）。详细步骤见 [POLYSPORTS-MCP.md](POLYSPORTS-MCP.md)。

---

## 界面导航结构

- **顶部栏**：面包屑导航 + **余额 / 总资产胶囊**（点击直达钱包状态）+ 当前管理员 + 退出按钮
- **左侧菜单（3 组 + 底部固定区）**：
  - **工作台**：总览
  - **赛事与下单**：足球赛事 · NBA 赛事 · 快速组合 · 组合交易（带已选腿数量角标）
  - **账本与复盘**：交易记录 · 每日盈亏 · 历史与导出
  - **底部固定**：系统管理

---

## 安全与隐私设计

- **管理员单账户会话**：Cookie 会话（`HttpOnly` / `Secure` / `SameSite=Strict`）+ 全站写接口同源 `Origin` 与 `X-CSRF-Token` 双重校验，登录带限流保护。
- **密钥不落地前端与仓库**：所有私钥、CLOB/Builder/Relayer API Key、外部数据源密钥与带密钥的 RPC 地址仅存放在本机受限 `.env` 或 systemd `LoadCredential` 凭据中，后端通过 `SecretStr` 隔离。
- **服务端日志自动脱敏**：API 与 Worker 启动时自动挂载日志脱敏过滤器，将异常堆栈与日志中的私钥、API 凭据、数据库密码及带令牌的 RPC URL 替换为 `[REDACTED]`。
- **生产环境隔离**：设置 `POLYSPORTS_ENVIRONMENT=production` 后自动关闭 `/docs`、`/redoc` 与 `/openapi.json`。

---

## 环境要求与本地运行

- **运行环境**：Python 3.11–3.14、`uv`、PostgreSQL 15+、Node.js 22.12+ / 24.x / 26+ 及 `npm`

```bash
# 1. 安装后端与前端依赖
uv sync --locked --group dev
cd frontend && npm ci && cd ..

# 2. 复制并填写环境变量（切勿提交真实 .env）
cp .env.example .env

# 3. 执行数据库迁移并初始化唯一管理员账户
uv run --locked alembic upgrade head
uv run --locked python -m backend.init_admin --username admin

# 4. 启动后端 API、后台 Worker 与前端开发服务
uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8000
uv run --locked python -m backend.worker
cd frontend && npm run dev
```

首次同步未来赛程可执行：

```bash
uv run --locked python -m backend.sync_cli football
uv run --locked python -m backend.sync_cli nba
```

---

## 生产部署与配套文档

- 正式 VPS（Nginx + TLS + systemd + 凭据托管 + 自动备份恢复）见 [DEPLOY.md](DEPLOY.md)。
- 部署完成后日常发版更新使用一键脚本（先构建后原子切换，失败自动回滚）：

```bash
sudo /opt/polysports-src/polysports/deploy/scripts/deploy.sh
```

- 验收边界与测试记录见 [ACCEPTANCE.md](ACCEPTANCE.md)。
- Codex MCP 接入指南见 [POLYSPORTS-MCP.md](POLYSPORTS-MCP.md)。

---

## 测试

```bash
# 后端单元测试（数据库集成测试需额外提供 POLYSPORTS_TEST_DATABASE_URL 指向空测试库）
uv run --locked pytest -q

# 前端单元测试、类型检查与生产构建
cd frontend
npm test
npm run build
npm run test:browser
```

---

## 服务器部署区域与推荐配置

本系统建议部署在 **Polymarket 开放区域** 内的服务器中。部署前可在服务器终端运行以下命令检测当前出口 IP 是否可用：

```bash
curl -s https://polymarket.com/api/geoblock | jq
```

若返回如下结果（核心看 `"blocked": false`），说明该服务器所在地区不受限制，可以正常部署并运行本项目：

```json
{
  "blocked": false,
  "ip": "93.177.x.x",
  "country": "TR",
  "region": "34"
}
```

### 开发者推荐服务器

作为开发者，本人实际将本项目部署在 **Genixnode.com** 位于土耳其（`TR`）的 VPS 上，性价比与稳定性都非常适合长期运行。点击下方图标即可前往注册：

<a href="https://genixnode.com/billing/aff.php?aff=38"><img src="docs/assets/genixnode.png" alt="Genixnode" width="240" /></a>

| 配置项 | 规格 |
|---|---|
| CPU | 2 vCPU（Xeon Platinum 8180） |
| 内存 | 4 GiB 总量 |
| 磁盘 | 40 GB |
| 参考价格 | $2.99 USD / 月 |

