# 留卷 · 社区档案馆保留与处置编目

北埠社区档案馆有 1 名主管、3 名编目员和一组外聘审计员。入库清单来自活动秘书组和馆务理事处，保管员以前用 `北埠移交登记.csv` 登记纸质档案盒，用共享表里的备注跟踪保留令，再凭各自抄录的标签签发交接。搜索相似历史盒困难，保留令不能自动覆盖新入库盒，部分签署会让外运清单和实体封签不一致。

留卷接收档案系列、馆内闭卷日期、盒位与实物封签。编目员可用既有验证样本获得类别建议，主管按封签签署同系列处置交接清单。仓储接收签名、封签及交接引用，可以逐盒确认。馆内周期和演示材料均为合成，没有连接真实档案销毁系统。

## 快速启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://localhost:18432/health
```

- 网关 18432、FastAPI 19432、PostgreSQL 17932。OpenAPI 在 `/openapi.json`。
- 技术栈为 Python、FastAPI、scikit-learn、psycopg、PostgreSQL、Redis、Nginx。五个容器分别负责网关、HTTP API、后台分类、事实表及心跳服务。
- 本地开发可从 `backend` 安装 `requirements.txt`，设置数据库及 Redis 连接后运行 `uvicorn main:app` 与 `python -m core.queue_worker`。
- 环境变量见 `.env.example`。`SEED_DEMO=true` 自动安装演示账号、2 个档案系列、3 盒和 18 个核准训练样本。使用自然键插入，重复播种保留已记录的业务数据。
- `backend/domain/` 按入库、样本训练、保留令和交接编目划分。`backend/migrations/` 保存表、约束和索引。`backend/core/` 提供用户、事务、审计和 worker。
- JWT 通过 `POST /auth/login` 获取，后续请求附上 `Authorization: Bearer <token>`。公开入口为健康检查及 OpenAPI。
- 采用 MIT License。

| 角色 | 演示账号 / 密码 | 工作入口 |
|---|---|---|
| 主管 `admin` | `admin` / `admin-wangxu-demo` | 建系列，核验训练例，发起和解除保留令，独立签派清单 |
| 编目员 `operator` | `operator` / `operator-wangxu-demo` | 入库登记、触发文本模型、提交和撤回复核提议 |
| 审计员 `viewer` | `viewer` / `viewer-wangxu-demo` | 查询系列、盒、保留令及清单，核对封签 |

## 当班剧本

1. 09:05 打开 `NQ-EVENT` 的入库清点，确认 `NQ-EVENT-A` 在西库一层 A-11、`NQ-EVENT-B` 在 A-12。
2. 09:15 核对旧的闭卷日期 2018-03-08、2019-07-18 及两枚封签 `NQ-SEAL-A`、`NQ-SEAL-B`。
3. 09:30 检查 `GET /catalog/coverage` 后，对 2 盒分别提交评估并轮询 `GET /jobs/{id}`，按建议使用内部短周期。
4. 09:45 编目员用两条评估提交各盒的处置提议。对已安装的 `NQ-FOUND-A` 检查永久类无法进入处置。
5. 10:10 主管登记跨盒的活动系列保留令，同时为 B 盒登记专项复核令。尝试签两盒交接时系统返回涵盖范围及在效保留令编号。
6. 11:00 接到系列移交复核完成通知，录入系列令解除说明。B 盒专项令仍会阻断整张清单，A 盒的提议继续处于待签。
7. 13:30 专项附件回馆后录入专项解令，使用 `北埠外运清点-11.csv` 对应的交接引用、两个档案盒和封签签署清单。
8. 15:00 审计员用清单编号核对逐盒封签，状态应为 `signed`，原提议不能撤回或进入第二张清单。

## 模型、状态及政策

输入为摘要文本和来自馆内已复核历史的类别标签，支持中文与英语文本。NFKC 归一、英文词计数及中文相邻字对产生稀疏特征，以 `MultinomialNB(alpha=1)` 拟合。验证例按编号排序供训练，并保存数据 SHA-256、各类概率及命中词数。每类至少 3 例，模型置信低于 0.60、零词命中或人工改变类别时，提议须带足够的人工复核说明。模型建议随训练样本变化，每次计算保留自己的证据快照。

`Retention` 指内部流程使用的 `short`（闭卷后 2 年）、`extended`（5 年）和 `permanent`（永久排除在处置外），由 `retention_policy.py`、样本与评估迁移、提议迁移和类别输入模型约束。二月末的闰日采用目标年的二月末。处置状态 `shelved`、`proposed`、`signed` 由 `DispositionState` 和 `proposals.py` 根据现行提议与签署清单导出。保留令通过解除时间标记状态，其原始理由与解除说明都留存。

主管与编目员必须是不同身份。同一系列的保留、解除、签署和提议都以系列行维持原子性。任何一箱未到期、受保留令覆盖、非同系列或缺少待签提议时，整张签署拒绝。成功的事务同时写入清单头和所有所列封签。

## 双语分巷与整批分流

入库摘要把中文正文和英文移交单抄在同一栏。评估计算先按文字脚本把摘要拆成 `zh`（中文正文）与 `en`（英文移交单）两条证据巷，各自用同一套已复核样本拟合的 `MultinomialNB` 独立评分，并在 `catalog_assessment_sides` 逐巷留存类别、概率、各类分数、命中词数与命中词；`catalog_assessments` 头仍保存整栏结果，既有提议与签署流程保持不变。

- **两边命中各自留痕**：`POST /boxes/{accession}/assessments` 仍是唯一评估入口，异步任务结果和 `GET /boxes/{accession}/assessments/{assessment_id}` 同时返回 `sides`（列表，中文巷在前）与 `lanes`（按 `zh`/`en` 索引），每巷含 `category`、`confidence`、`scores`、`matched_terms`、`matched_tokens`、`recognizable`、`evidence_status`。
- **一边没有可识别词须写明缺哪边**：某巷文本为空或与训练词表零命中时，评估头 `missing_sides` 与分流结果 `missing_sides` 直接给出 `zh` 或 `en`，并附中文理由（例如“缺少英文移交单侧可识别词”）。
- **晚到补件不能替旧建议补齐另一侧**：补件经 `POST /boxes/{accession}/supplements` 登记（`text`、`source_ref`、`lane=auto|zh|en`），可由 `GET /boxes/{accession}/supplements` 核对；补件只进入之后新评估的输入快照（`input_digest` 含补件），旧评估及其逐巷记录永不改写。
- **规则更新后旧建议不失效**：每个评估和每个分流批次都盖 `rule_version`（当前 `bilingual-triage-v1`），规则参数在 `catalog_rule_versions` 留版本。主管可用 `POST /catalog/rules/versions` 发布新版本（仅影响此后新建批次），`GET /catalog/policy` 查看生效版本；旧评估、旧提议仍可提交并签署。
- **两边类别不同不得直接进待签**：两条可识别巷类别不一致时，`POST /boxes/{accession}/proposal` 返回 409 并列出两边类别，附复核说明也不能绕过；该盒由分流判为 `category_conflict`，经 `POST /catalog/triage-results/{result_id}/review` 登记 `cleared` 复核结论后才允许提交提议。
- **名额有限、整批由系统裁决、每盒留结果**：`POST /catalog/triage-batches`（别名 `POST /catalog/triage`）接收 `{accessions?, review_capacity?}` 并入队 `catalog_triage`；省略 `accessions` 时覆盖所有尚未进入签署清单的盒。裁决优先级为类别冲突（0）、缺一边（1）、弱证据（2）、两边一致（3），同级按风险分与编号排序分配名额：名额内为 `manual_review` 并带 `review_slot`；冲突盒名额不足时为 `review_waiting`，依然不得直接待签；其余候选转 `proposal_ready` 并保留 `review_capacity_deferred` 代码。每盒一行 `box_triage_results`，可用 `GET /catalog/triage-batches/{id}`（别名 `GET /catalog/triage/{id}`）、`GET /catalog/triage-batches` 和 `GET /boxes/{accession}/triage` 查阅路由、决策码、中英文理由、缺边、建议类别与两巷证据。

## 目录结构

```text
├── backend/                 FastAPI 应用、业务处理和后台任务
│   ├── main.py              应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile           构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt     Python 依赖清单
│   ├── core/                运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py        读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py   登录和身份查询接口
│   │   ├── jobs.py          后台任务入队与状态查询
│   │   ├── jsonutil.py      任务结果入库 JSONB 前的原生值归一
│   │   └── queue_worker.py  从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/              档案盒入库、类别建议、保留令与逐盒处置
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── accessions.py    登记档案系列、库位和封签
│   │   ├── text_model.py    根据样本生成档案类别建议（含命中词）
│   │   ├── bilingual.py     中英分巷、缺边/冲突裁决与复核名额分配
│   │   ├── assessments.py   评估入队、整栏与逐巷证据快照
│   │   ├── supplements.py   晚到补件记录（不回写旧评估）
│   │   ├── triage.py        整批分流、规则版本与复核结论
│   │   ├── triage_routes.py 分流批次、逐盒结果与规则版本 API
│   │   ├── holds.py         登记和检查档案保留令
│   │   ├── manifests.py     生成处置交接清单并记录逐盒确认
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖档案入库、类别学习、保留令、双语证据与分流
│   │   ├── 001_core.sql     创建账号、审计事件和任务队列表
│   │   └── 050_bilingual_triage.sql  逐巷证据、补件、分流批次、每盒结果与规则版本
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
