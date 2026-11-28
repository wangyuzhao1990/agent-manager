# Test Manager

面向 Agent 评测的平台控制器：用户注册/登录，按前端配置把测试镜像拉起为
**Kubernetes `batch/v1` Job**（Coding / PRDBench 与 Claw / 个人助理两类套件）。镜像内
包含 Codex SDK、cc-switch、watchtower 与测试用例；控制面负责身份、配置校验、
Job/Secret 生命周期、状态同步和日志查看。

```
浏览器 (原生 SPA)
      │  HTTPS / Bearer session token
      ▼
FastAPI 控制面 ────────────────► Kubernetes API
  ├─ 注册 / 登录 / 会话            ├─ Secret  (OPENAI_API_KEY 等)
  ├─ 任务校验 / 配额               ├─ Job     (batch/v1, 1 pod)
  ├─ 评测用例目录 / 可复用凭据      └─ Pod / logs
  ├─ Job handlers (k8s/)
  ├─ SQLite / PostgreSQL (users, sessions, tasks, credentials)
  └─ 后台 reconciler：每 5s 同步 Job 状态、回收 Secret
```

## 目录

```
backend/app/
  main.py                 FastAPI 应用工厂、静态前端、健康检查
  config.py               TM_* 环境变量
  ids.py                  ULID + 前缀（usr_ / tsk_），Job 名称规范化
  models.py               users / sessions / tasks（SQLAlchemy）
  security.py             argon2id 密码、SHA-256 会话令牌
  deps.py                 DB / 认证依赖（含 require_admin）
  api/auth.py             注册、登录、登出、me、修改密码
  api/admin.py            管理员：用户目录、启用/禁用、角色、重置密码、概览
  api/tasks.py            提交、列表、详情、日志、取消、删除
  api/catalog.py          coding / claw 评测目录（套件、用例描述、平台）
  api/credentials.py      可复用供应商凭据（只存密文，永不回传 key）
  api/meta.py             前端所需的默认值与限制
  k8s/manifest.py         Job/Secret 清单构建（纯函数，可单测）
  k8s/jobs.py             ★ Kubernetes handlers：创建/读取/删除/日志
  k8s/client.py           集群连接（in-cluster / kubeconfig，惰性初始化）
  services/tasks.py       任务编排、凭据解析、状态合并、配额
  services/credentials.py Fernet 加密凭据存储
  services/admin.py       管理员账号管理查询
  services/controller.py  后台 reconciler 循环
  data/prdbench_catalog.json  coding 50 条 + claw 300 条用例（含复杂度评分）
tools/build_catalog.py   从 PRDBench / Claw-Eval 数据重建用例目录与复杂度评分
frontend/                 无构建步骤的 SPA（index.html / theme.js / styles.css / app.js）
deploy/                   Namespace / RBAC / ConfigMap / PVC / Deployment / Service
backend/tests/            50 个用例，不需要真实集群
```

## 快速开始（本机）

```bash
cd /root/test_manager
python3 -m venv .venv && source .venv/bin/activate     # 或复用已有环境
pip install -r backend/requirements-dev.txt
cp .env.example .env                                   # 按需修改
make dev                                               # http://localhost:8080
```

首次启动会自动创建管理员 **`admin` / `Hw123456`**（可用 `TM_BOOTSTRAP_ADMIN_*`
覆盖）。登录后请在右上角“修改密码”立即更换；管理员界面可管理所有用户并查看
所有用户的测试任务、用例与日志。若不需要自动创建管理员，把两个 bootstrap
变量同时设为空字符串。

默认 `TM_K8S_MODE=auto`：本机有 `~/.kube/config` 时用 kubeconfig，否则应用仍可
启动，但创建任务会返回 503。可设置 `TM_K8S_MODE=kubeconfig` 并指定
`TM_KUBECONFIG`。任务 Job/Secret 会创建在 `TM_K8S_NAMESPACE`（默认
`test-manager`）中，因此该 namespace 与 runner ServiceAccount 需要预先存在：

```bash
kubectl apply -f deploy/00-namespace.yaml -f deploy/10-rbac.yaml
# 本机创建 Job 时使用的身份需要有 deploy/10-rbac.yaml 中 Role 的权限。
```

镜像只由管理员配置：用户前端不提供版本选择，只读显示当前生效的默认镜像，提交的
任务始终使用最新默认值。管理员可以登录后在“管理后台 → Runner 镜像”里切换镜像
版本，无需改动 ConfigMap：

```bash
export TM_DEFAULT_JOB_IMAGE=localhost/agent-test-runner:0.2.2
export TM_ALLOWED_IMAGE_PREFIXES=localhost/
```

管理后台的选择保存在 `TM_DATA_DIR` 的 SQLite 中（`settings` 表），优先于
`TM_DEFAULT_JOB_IMAGE`；用户前端提交任务时固定传 `"default"`，在创建任务时
解析为当前生效的镜像，因此切换只影响新建任务，用户无需也无法选择版本。

本机用 Podman/containerd 直接导入镜像时（不推仓库），还要把 Job 固定到已完成
`ctr -n k8s.io images import` 的节点：

```bash
export TM_K8S_NODE_SELECTOR=kubernetes.io/hostname=192.168.0.10
```

Runner 镜像的构建、镜像内容与 claw 数据集说明见 `/root/agent_test/README.md`。

## 部署到 Kubernetes

```bash
# 1. 构建并推送控制面镜像
podman build -t registry.example.com/platform/test-manager:0.5.4 .
podman push registry.example.com/platform/test-manager:0.5.4

# 2. 修改 deploy/20-config.yaml 中的镜像/仓库白名单等；修改 40-deployment.yaml 的 image
# 3. 初始管理员：默认 admin / Hw123456（首次登录后立即在页面修改）。
#    如需自定义，创建 secret 覆盖（两个变量需同时设置）：
kubectl -n test-manager create secret generic test-manager-secrets \
  --from-literal=TM_BOOTSTRAP_ADMIN_USERNAME=admin \
  --from-literal=TM_BOOTSTRAP_ADMIN_PASSWORD="$(openssl rand -base64 24)" \
  --from-literal=TM_BOOTSTRAP_ADMIN_EMAIL=ops@example.com

# 4. 部署
kubectl apply -f deploy/        # 自动忽略 *.yaml.example
kubectl -n test-manager rollout status deploy/test-manager

# 5. 访问（端口转发或启用 60-ingress.yaml.example）
kubectl -n test-manager port-forward svc/test-manager 8080:80
```

注意：

- `replicas: 1` + `strategy: Recreate`：SQLite 单写者、reconciler 未做选主。
- Job 与 Secret 都在 `test-manager` namespace；runner pod 使用 `test-runner`
  ServiceAccount（无权限、不挂载 token）。
- namespace 启用了 **Pod Security Admission restricted**。Job 清单默认满足该
  标准（non-root 10001、seccomp RuntimeDefault、drop ALL、禁止提权）。若测试镜像
  必须以 root 运行，需要关闭 `TM_K8S_RUN_AS_NON_ROOT` 并调整 namespace 的 PSA 标签。
  同理，runner Job 不能使用 `hostPath`；持久化产物必须通过 PVC。
- Runner 产物持久化：`deploy/15-artifact-pvc.yaml` 用 10 节点上的 local PV
  暴露 `/data/test-manager/runner-artifacts`，PVC 名为 `test-runner-artifacts-10`。
  首次部署先在 10 上创建目录：
  `install -d -o 10001 -g 10001 -m 0770 /data/test-manager/runner-artifacts`。
  `TM_K8S_ARTIFACT_PVC` 设置后，Job 会把它挂到 `/artifacts`，Runner 在测试结束后写入
  `/artifacts/<task_id>/watchtower_logs.7z`；节点上的对应路径为
  `/data/test-manager/runner-artifacts/<task_id>/watchtower_logs.7z`。
  不设置该变量则不挂载、不打包。
- 日志包下载：manager Deployment 将同一个 PVC **只读**挂载到 `/artifacts`，并在
  ConfigMap 设置 `TM_ARTIFACT_LOCAL_DIR=/artifacts`。任务详情和列表页随后会出现
  “下载日志包 (.7z)” 按钮；后端 `GET /api/v1/tasks/{id}/artifact` 只允许任务所有者
  和管理员下载。下载文件名带运行时间后缀 `<job>-watchtower-logs-YYYYMMDDHH.7z`
  （优先取结束时间，其次开始/创建时间；浏览器端按本地时区生成，API 响应头为服务器时间）。
  未设置 `TM_ARTIFACT_LOCAL_DIR` 时接口返回 404，UI 不显示按钮。
  由于是 local PV，manager Pod 也必须调度到 10（`40-deployment.yaml` 已带 nodeSelector）。
- 生产环境在 Ingress 处启用 TLS；`Cookie` 未使用，认证为 `Authorization: Bearer`。
- 已有 ELB：`deploy/50-service.yaml` 通过 `kubernetes.io/elb.id` 绑定指定 ELB，并用
  `kubernetes.io/elb.class` 声明类型（`union` = 共享型，`performance` = 独享型）。
  ELB 必须具备 L4 能力，纯 L7 的 ELB 无法作为 Service 的负载均衡器。
- 私有镜像仓库：创建 imagePullSecret，并在 ConfigMap 设置
  `TM_K8S_IMAGE_PULL_SECRETS`。

## 用户与唯一 ID

- 注册时生成 `usr_<ULID>`：48 位毫秒时间戳 + 80 位随机数，Crockford Base32，26 字符。
- `users.id` 是主键，数据库唯一约束是“全局唯一”的最终保证；用户名、邮箱另有唯一索引。
- 任务 ID 为 `tsk_<ULID>`；Job 名由 `ids.job_name_for()` 转为 DNS-1123 合法名称
  （`tm-<ulid>`），Secret 名为 `<job>-env`。
- 密码使用 argon2id；登录成功后签发 256 位随机不透明令牌，数据库只保存其 SHA-256，
  `logout`/过期即时失效，不依赖 JWT 黑名单。

## 任务 API

| Method | Path | 说明 |
|---|---|---|
| POST | `/api/v1/auth/register` | 注册并直接返回会话令牌（20 次/15 分钟/IP） |
| POST | `/api/v1/auth/login` | 登录（失败 10 次/15 分钟/IP+账号 限流） |
| GET | `/api/v1/auth/me` | 当前用户 |
| POST | `/api/v1/auth/password` | 修改自己的密码（撤销全部旧会话并返回新令牌） |
| POST | `/api/v1/auth/logout` | 撤销当前会话 |
| GET | `/api/v1/meta` | 前端默认值、限制、环境变量契约 |
| GET | `/api/v1/catalog` | coding 套件、用例编号/描述、平台元数据（需登录） |
| GET | `/api/v1/credentials` | 当前用户的供应商配置（仅 label/平台/模型/URL/掩码/长度/最近使用） |
| POST | `/api/v1/credentials` | 保存供应商配置；`api_key` 立即用 Fernet 加密，响应不回传 key |
| DELETE | `/api/v1/credentials/{id}` | 删除自己的供应商配置 |
| GET | `/api/v1/models` | 当前用户保存的模型名称列表 + 内置推荐模型（需登录） |
| POST | `/api/v1/models` | 添加模型名称（按账号隔离，同名 409） |
| DELETE | `/api/v1/models/{id}` | 删除自己添加的模型名称 |
| GET | `/api/v1/admin/overview` | 管理员概览（用户/任务计数） |
| GET | `/api/v1/admin/users?search=&role=&is_active=` | 用户目录（含任务数） |
| PATCH | `/api/v1/admin/users/{id}` | 启用/禁用用户、调整角色 |
| POST | `/api/v1/admin/users/{id}/password` | 管理员重置用户密码 |
| GET | `/api/v1/admin/runner-images` | 当前 Runner 镜像、来源、可选版本与允许前缀 |
| PUT | `/api/v1/admin/runner-images` | 切换 Runner 镜像 / 维护版本列表 / `{"reset": true}` 恢复环境变量默认 |
| POST | `/api/v1/tasks` | 创建 Secret + Job |
| GET | `/api/v1/tasks?status=&limit=&offset=` | 分页任务列表 |
| GET | `/api/v1/tasks/{id}` | 详情（顺带实时刷新一次状态） |
| GET | `/api/v1/tasks/{id}/logs?tail_lines=500&timestamps=false` | 容器日志 |
| GET | `/api/v1/tasks/{id}/artifact` | 下载 Watchtower 日志压缩包（所有者/管理员），文件名形如 `<job>-watchtower-logs-YYYYMMDDHH.7z` |
| POST | `/api/v1/tasks/{id}/cancel` | 删除 Job 及其 Pod，标记 cancelled |
| DELETE | `/api/v1/tasks/{id}?force=false` | 清理 Job/Secret 并删除记录 |
| GET | `/healthz`, `/readyz` | 存活 / 就绪（DB） |

OpenAPI: `/api/docs`。

### 提交示例

先保存一次供应商凭据，后续任务只引用 `cred_...`，明文 key 不再经过任务接口：

```bash
TOKEN=$(curl -s http://localhost:8080/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"correct-horse-battery"}' | jq -r .access_token)

CRED=$(curl -s http://localhost:8080/api/v1/credentials \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
    "label": "huawei-prod",
    "platform": "huawei",
    "model": "glm-5.3",
    "base_url": "https://api.example.com/v1",
    "api_key": "sk-..."
  }' | jq -r .id)

curl -s http://localhost:8080/api/v1/tasks \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d "{
    \"name\": \"prdbench-dev-1-3\",
    \"image\": \"registry.example.com/agent-tests/codex-runner:0.1.0\",
    \"runner\": {
      \"benchmark\": {
        \"suite\": \"coding\",
        \"tasks\": \"1-3\",
        \"repeat\": 2,
        \"phase\": \"dev\",
        \"platform\": \"huawei\",
        \"provider_url\": \"https://api.example.com/v1\",
        \"model\": \"glm-5.3\"
      },
      \"credential_id\": \"$CRED\",
      \"switch_delay_seconds\": 30,
      \"watchtower_enabled\": true
    },
    \"resources\": {\"cpu_request\": \"1\", \"cpu_limit\": \"2\", \"memory_request\": \"1Gi\", \"memory_limit\": \"4Gi\"},
    \"timeout_seconds\": 7200,
    \"backoff_limit\": 1,
    \"ttl_seconds_after_finished\": 86400,
    \"image_pull_policy\": \"IfNotPresent\"
  }"
```

`runner.benchmark.tasks` 接受 `1`、`1-3`、`1,3-5` 等紧凑写法，服务端会规范化并展开为用例 ID；
`repeat` 受 `TM_MAX_REPEAT_PER_TASK` 限制。也可以直接传 `runner.api_key`（一次性 key，不保存），
但同一请求不能同时传 `api_key` 和 `credential_id`。

## Kubernetes handlers（`backend/app/k8s/`）

`JobManager` 是唯一接触集群的组件：

1. **Secret 先行**：`OPENAI_API_KEY`、`env[].secret=true` 写入 `<job>-env`（Opaque，
   带 `test-manager/task-id` 标签）。所有 secret 值通过 `secretKeyRef` 注入容器，
   不会出现在 Job 清单、API 响应或 `tasks.spec_json` 中。
2. **Job 清单**（`manifest.py`，纯函数）：
   - `batch/v1`，`completions=1`、`parallelism=1`、`restartPolicy=Never`；
   - `activeDeadlineSeconds` = timeout，`backoffLimit`，`ttlSecondsAfterFinished`；
   - 资源 requests/limits、镜像拉取策略、可选 imagePullSecrets；
   - 安全上下文：non-root、禁止提权、drop ALL、seccomp RuntimeDefault、可选只读根文件系统；
   - 挂载空目录 `/tmp`、`/workspace`，关闭 ServiceAccount token 自动挂载；
   - 标签 `test-manager/task-id`、`test-manager/user-id`，便于检索和清理。
3. **状态**：Job 条件（Complete/Failed）优先，其次 Pod phase、容器 waiting/terminated
   原因；映射为 `queued → pending → running → succeeded|failed|missing(lost)`。
4. **日志**：按 `job-name` 标签找到 Pod，读取 `runner` 容器最后 N 行。
5. **删除/取消**：先以 `propagationPolicy=Background` 标记 Job 删除，再用
   `gracePeriodSeconds=0` 显式删除其 Pod 并回收 Secret；记录保留为 `cancelled`。
   删除 API 记录时同步清理 K8s 资源（失败可用 `force=true`）。

后台 reconciler 每 `TM_CONTROLLER_INTERVAL_SECONDS` 秒把活跃任务的 K8s 状态写回
数据库；Job 消失超过宽限期标记为 `lost`；终态任务的一次性 Secret 自动清理。创建
Job 后若数据库写入失败，会立即删除 Job/Secret 做补偿。

## Runner 镜像契约

容器名固定为 `runner`，入口脚本以 **退出码 0/非 0** 表示任务成功/失败。控制面注入：

| 环境变量 | 含义 |
|---|---|
| `TM_TASK_ID` / `TM_TASK_NAME` / `TM_USER_ID` | 任务与用户标识（ULID） |
| `TM_TASK_SPEC` | 完整、脱敏的配置 JSON（不含 API key），`main.py` 优先解析它 |
| `TM_TEST_CASES` | 换行分隔的用例列表（可选） |
| `CODEX_MODEL` | Codex SDK 模型 |
| `OPENAI_BASE_URL` | API Base |
| `OPENAI_API_KEY` | 来自 Secret（`secretKeyRef`），只用于运行时 |
| `CC_SWITCH_PROFILE` | cc-switch profile |
| `TM_SWITCH_DELAY_SECONDS` | cc-switch 切换后的等待秒数（默认 30） |
| `TM_WATCHTOWER_ENABLED` | `1` / `0` |
| `TM_BENCH_SUITE` | 结构化评测套件：`coding` / `claw` |
| `TM_BENCH_TASKS` | coding：规范化后的任务编号，如 `1-3` |
| `TM_BENCH_REPEAT` | 每个样本/用例重复次数 |
| `TM_BENCH_PHASE` | coding：`dev` / `debug` / `eval` / `all` |
| `TM_BENCH_PLATFORM` | `testbed` / `huawei` / `siliconflow` |
| `TM_BENCH_PROVIDER_URL` | 供应商上游 base URL |
| `TM_BENCH_MODEL` | 评测模型名 |
| `TM_BENCH_LEVELS` | claw：档位，如 `general` / `general,multi_turn` |
| `TM_BENCH_LIMIT` / `TM_BENCH_SKIP` | claw：每档截断/跳过样本数 |
| `TM_BENCH_IDS` | claw：样本编号（`1-3,5`）或任务 ID（`T001,T002`） |
| `TM_BENCH_DATASET_DIR` | claw：数据集根目录 |
| `TM_BENCH_WORKSPACE` | claw：Codex 工作目录 |
| `TM_BENCH_FIXTURES_SOURCE` | claw：只读 fixtures 母本目录 |
| `TM_BENCH_APPROVAL_MODE` | claw：`never` / `auto_review` |
| `TM_BENCH_GAP_SEC` / `TM_BENCH_WARMUP` | claw：样本间隔 / 预热请求数 |
| `TM_BENCH_PURGE_WORKSPACE` | claw：`1` / `0`，启动前清空 workspace |
| `TM_BENCH_PURGE_BETWEEN_SAMPLES` | claw：`1` / `0`，样本间清空 |
| `TM_BENCH_PURGE_EACH_REP` | claw：`1` / `0`，每次重复前清空 |
| `TM_BENCH_PURGE_KEEP` | claw：清理时额外保留的目录 |
| `TM_BENCH_RESTORE_FIXTURES` | claw：`1` / `0`，每样本恢复 fixtures |

`/root/agent_test/main.py` 是参考 runner 入口：解析 `TM_TASK_SPEC`，在 cc-switch 中
查找/创建对应供应商（本地 watchtower 代理 `127.0.0.1:8024`），需要时启动 Xvfb，
然后执行
`run_prdbench_three_platforms.py --model-name ... --platforms ... --bench-cmd "..."`，
最后把脱敏结果写到 `/workspace/agent_test_result.json`。以上名称属于保留变量，
用户自定义 env 不能覆盖。`TM_TASK_SPEC` 示例：

```json
{"task_id":"tsk_...","user_id":"usr_...","name":"...","image":"...",
 "command":[],"args":[],
 "runner":{"test_cases":["coding-1","coding-2","coding-3"],
           "model":"glm-5.3","api_base":"https://api.example.com/v1",
           "provider_profile":null,"switch_delay_seconds":30,
           "watchtower_enabled":true,"extra_args":[],"has_api_key":true,
           "benchmark":{"suite":"coding","tasks":"1-3","repeat":2,"phase":"dev",
                        "platform":"huawei","provider_url":"https://api.example.com/v1",
                        "model":"glm-5.3"},
           "credential_id":"cred_...","credential_label":"huawei-prod"},
 "env":[{"name":"LOG_LEVEL","secret":false,"value":"debug"}],
 "resources":{"cpu_request":"1","cpu_limit":"2","memory_request":"1Gi","memory_limit":"4Gi"},
 "timeout_seconds":7200,"backoff_limit":1,"ttl_seconds_after_finished":86400,
 "image_pull_policy":"IfNotPresent"}
```

Claw 任务的 benchmark 示例（`main.py` 会生成
`--bench-cmd "python scripts/codex_claw_bench.py --dataset-dir ... --levels general --limit 1 --repeat 1 --workspace ... --fixtures-source ..."`）：

```json
{"suite":"claw","levels":"general","limit":1,"repeat":1,
 "platform":"siliconflow","provider_url":"https://api.siliconflow.cn/v1",
 "model":"deepseek-ai/DeepSeek-V4.1-Flash",
 "dataset_dir":"claw-eval","workspace":"codex_workspace",
 "fixtures_source":"claw-eval","approval_mode":"never","gap_sec":1,
 "warmup":0,"purge_workspace":true,"purge_between_samples":true,
 "purge_each_rep":false,"restore_fixtures":true}
```

## 配置

全部配置见 `.env.example` 与 `deploy/20-config.yaml`。常用项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `TM_K8S_MODE` | auto | auto / in-cluster / kubeconfig / disabled |
| `TM_K8S_NAMESPACE` | test-manager | Job 与 Secret 所在 namespace |
| `TM_DEFAULT_JOB_IMAGE` | 空 | 前端“默认镜像” |
| `TM_ALLOWED_IMAGE_PREFIXES` | 空（允许全部） | 逗号分隔的镜像前缀白名单 |
| `TM_K8S_NODE_SELECTOR` | 空 | 可选 `key=value,...`，用于把 Job 固定到本地已导入镜像的节点 |
| `TM_K8S_ARTIFACT_PVC` | 空 | 挂载到 runner Job 的 PVC 名；设置后 Runner 会打包 Watchtower 日志 |
| `TM_K8S_ARTIFACT_MOUNT_PATH` | /artifacts | PVC 在 runner 容器内的挂载路径 |
| `TM_ARTIFACT_LOCAL_DIR` | 空 | manager 侧只读挂载路径；设置后启用日志包下载接口与按钮 |
| `TM_MAX_ACTIVE_TASKS` | 3 | 每用户活跃任务数 |
| `TM_MAX_PENDING_TASKS` | 2 | 每用户 queued/pending 数 |
| `TM_MAX_CASES_PER_TASK` | 300 | 单任务用例上限 |
| `TM_MAX_REPEAT_PER_TASK` | 20 | 单条用例最大重复次数（1–100） |
| `TM_CREDENTIAL_KEY` | 空 | 凭据加密 Fernet key；空则生成 `<TM_DATA_DIR>/credential.key`（0600） |
| `TM_MAX_TIMEOUT_SECONDS` | 86400 | 任务最长运行时间 |
| `TM_CONTROLLER_ENABLED` | true | 后台状态同步 |

## 前端

- 原生 SPA，无构建步骤；CSP 为 `default-src 'self'`，因此主题切换只使用
  `data-theme` 属性与 CSS 变量，不写内联样式。
- 每个配置项旁的圆圈问号在悬浮/聚焦/点击时弹出说明，解释对应指标与默认值。
- coding 套件从 `/api/v1/catalog` 读取 50 条用例；支持按编号/描述搜索，编号输入框
  接受 `1`、`1-3`、`1,3-5`，勾选用例会同步更新编号。
- coding / claw 用例列表都显示复杂度徽标（低 / 中 / 高 / 超高），悬浮可查看
  0-100 评分及各维度构成；列表按编号升序排列。
- claw 套件支持档位（general / multi_turn / multimodal）、每档样本数、skip、样本
  IDS、数据集/工作区/fixtures 路径、审批模式、间隔、预热、清理策略等参数；表单会
  随套件切换显示对应字段。选定档位后，用例列表只展示该档位的样本（多档位时按档位
  分组、组内编号升序），勾选会写入任务 ID；若 limit/skip 会在 IDS 过滤前截断已选
  用例，提交时会报错提示。
- 运行时高级选项（cc-switch 等待、watchtower 抓包）、资源 requests/limits 与 Job 策略
  （超时、失败重试、完成后保留、镜像拉取策略）仅管理员可见可配置；普通用户表单
  不显示这些控件，服务端也会拒绝非管理员显式传入这些字段，统一使用服务端默认值。
- 用例目录与复杂度评分由脚本生成：在能访问数据集的机器上执行
  `python3 tools/build_catalog.py`（默认读取 `AGENT_TEST_ROOT=/root/agent_test` 下的
  `prdbench/PRDBench` 与 `claw-eval`）；`--check` 可校验目录是否过期。评分规则记录在
  目录的 `complexity_model` 字段中。
- 供应商配置由 label、测试平台、模型名称、供应商 URL 和加密 API Key 组成，保存为
  `cred_...` 复用：列表只显示 label、平台、模型、URL、掩码、key 长度和最近使用时间，
  浏览器不会拿到明文或片段；任务创建时后端解密并只注入运行时 Secret。使用配置时，
  若任务未填模型/URL，后端会用配置中的值补齐；普通用户和管理员都只能管理自己的配置。
  “保存供应商配置”是独立操作，不提交任务、不校验任务名称；在供应商字段中按 Enter
  会保存配置（或阻止误提交任务），不会触发任务表单提交。
- 模型名称改为列表选择：账号可在控制台添加/删除自己的模型名（按账号隔离，保存在
  SQLite `model_names` 表），内置推荐模型始终可选且不可删除；已保存供应商配置里的
  模型也会出现在“已保存配置”分组。新增/删除只影响选择列表，不会修改已有供应商配置。
- 右上角可切换深色/浅色；选择保存在 `localStorage`（`tm.theme`），首次访问
  跟随系统 `prefers-color-scheme`。
- 管理员登录后顶部出现“管理后台”：可搜索/过滤用户、启用/禁用、调整角色、
  重置密码，并查看所有用户的测试任务、用例数量、状态和日志。普通用户只能
  看到自己的任务，后端同样强制隔离。
- “管理后台 → Runner 镜像”可切换新建任务使用的 runner 镜像版本：维护版本
  候选列表、一键切换、恢复环境变量默认。切换立即生效且无需重启；已有任务
  保持原镜像。镜像仍受 `TM_ALLOWED_IMAGE_PREFIXES` 约束。
- “管理后台 → 供应商配置”可添加/删除管理员账号自己的供应商配置（测试平台、
  模型名称、供应商 URL、API Key）；普通用户在控制台“供应商配置”区域管理自己
  的配置。配置按账号隔离，密钥只保存 Fernet 密文。

## 测试

```bash
make test
# 66 passed — 覆盖注册/登录/限流/会话过期、修改密码、管理员权限与用户管理、
# 任务创建与补偿、Secret 注入、状态同步（含 backoff 重试判定）、日志、
# 取消/删除、配额、跨用户隔离、管理员查看全部任务、Runner 镜像运行时切换、
# Job 清单与安全上下文、评测目录、凭据加密/隔离/不回传、模型名称列表、benchmark 校验与
# Secret 注入。
```

测试通过注入 `FakeJobManager` 完成，不需要 kubeconfig 或集群。

## 生产注意事项

- **初始管理员密码**：默认 `admin` / `Hw123456` 仅用于首次引导，服务又通过公网
  ELB 暴露时尤其危险。首次登录后必须立即修改；也可以用
  `TM_BOOTSTRAP_ADMIN_PASSWORD` 在首次启动前覆盖。
- **HTTPS**：在 Ingress 终止 TLS；Bearer token 存在浏览器 localStorage，避免在
  不可信页面/共享设备使用。CSP 仅允许同源脚本与样式。
- **单副本**：登录限流在进程内，reconciler 无选主。改用 PostgreSQL 后可扩展 Web
  副本，但应把 reconciler 拆成单独的单副本 Deployment（当前实现以
  `TM_CONTROLLER_ENABLED=false` 关闭 Web 副本中的循环）。
- **数据库**：PostgreSQL 需要安装 `psycopg[binary]` 并将 `TM_DATABASE_URL` 指向它；
  SQLite 模式不要多副本共享 RWO 卷。
- **镜像白名单**：生产必须设置 `TM_ALLOWED_IMAGE_PREFIXES`，避免用户拉起任意镜像。
- **凭据密钥**：`TM_CREDENTIAL_KEY` 丢失或轮换会使已保存的 API key 无法解密；请把它
  放在 Secret 中并备份。单副本时自动生成的 `credential.key` 位于数据卷，勿删除。
- **runner 镜像**：仓库不内置 agent_test 运行镜像；需自行构建并设置
  `TM_DEFAULT_JOB_IMAGE` / `TM_ALLOWED_IMAGE_PREFIXES`（见 `/root/agent_test/Dockerfile`）。
  当前镜像内置 claw `general` 档位的 parquet 与 fixtures；`multi_turn` 样本无
  fixtures，`multimodal` 体积较大，使用前应挂载完整数据集并调整
  `dataset_dir` / `fixtures_source`。
- **URL 清洗**：`provider_url` 只保留 scheme/host/port/path，userinfo、query 和
  fragment 会被丢弃，避免把密钥写进 `tasks.spec_json` 或 API 响应。
- **日志**：容器日志仅支持按需 tail，不落盘；Watchtower 日志由 runner 打包为
  `watchtower_logs.7z` 写入产物 PVC，并通过 `GET /api/v1/tasks/{id}/artifact` 下载。
  其他产物/报告仍建议由 runner 推送到对象存储。
- **清理**：Job 通过 `ttlSecondsAfterFinished` 自动删除；数据库记录需用户删除或自行
  增加保留策略。
