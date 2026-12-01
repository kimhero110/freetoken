# FreeToken · 免费 Token 情报局

> 用免费 Token 做工具，也提醒自己保持思考。

[![Website](https://img.shields.io/badge/Website-freetokens.info-18181b.svg?style=flat-square)](https://freetokens.info)
[![GitHub Stars](https://img.shields.io/github/stars/kimhero110/freetoken?style=flat-square&color=18181b)](https://github.com/kimhero110/freetoken)
[![License](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

FreeToken 收录全球大模型和开发者平台的免费额度、官方入口、核验来源与接入方式。当前收录 71 个平台（`data/platforms/*.yaml`，与 `data/platforms.json` 一致）。本仓库作为数据平面与公开展示层（主站 + WitKit Studio 4），与运营控制面仓库 [freetoken-wechat-publisher](https://github.com/kimhero110/freetoken-wechat-publisher) 协同完成队列分诊、远程审批与内容分发。

## 核心原则

- 不把网页或 LLM 输出直接当作可信事实。
- 未知的手机、绑卡、地区和限流条件明确显示为“未核实”。
- 只有已标记为 OpenAI 兼容的平台才生成 Chat Completions 示例。
- 每条正式平台数据必须通过 Schema 校验并包含核验来源。
- 构建产物通过独立发布工作流部署，候选数据不会触发生产发布。

## 架构

```text
data/platforms/*.yaml
        |
        v
fetch_sources.py -> extract.py -> data/candidates/*.yaml
                                      |
                                人工审核批准
                                      |
                                      v
                              正式平台 YAML
                                      |
                    compile_data.py + tests + Astro build
                                      |
                                      v
                               deploy 分支
```

## 本地开发

环境要求：Node.js 22、Python 3.11。

```bash
git clone https://github.com/kimhero110/freetoken.git
cd freetoken

python -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r scripts/requirements.lock

python -m unittest discover -s tests -v
python scripts/compile_data.py

cd site
npm ci
npm test
npm run dev
```

Windows PowerShell 激活虚拟环境时使用：

```powershell
.venv\Scripts\Activate.ps1
```

## 数据更新流程

1. `python scripts/fetch_sources.py` 检测来源变化。
2. 配置 LLM 环境变量后运行 `python scripts/extract.py`。
3. 提取结果写入 `data/candidates/`，不会修改正式数据。
4. 使用 `python scripts/review_candidates.py --list` 查看候选。
5. 核对来源和差异后，运行 `python scripts/review_candidates.py --approve <candidate-id>`。
6. 审批命令会更新正式数据并执行数据编译与站点构建；失败时回滚修改并保留候选。
7. 将审核后的改动通过 PR 合并到 `main`，发布工作流会测试并部署同一个构建产物。

首次启用发布前，仓库管理员必须在 GitHub 的 `production` Environment 中配置 required reviewers，并将允许部署的分支限制为 `main`。工作流本身也拒绝从 PR、标签或其他分支部署，并会等待 Cloudflare Pages 检查成功后才报告发布完成。`main` 分支由 repository ruleset 完整保护：禁止 force push 与分支删除，且所有变更（包括自动化数据提交）必须通过 PR 并通过 `build` 状态检查。自动化写入使用专属 GitHub App `freetoken-bot`（每次运行铸造短时效令牌，凭据仅存于 `APP_ID`/`APP_PRIVATE_KEY` Secrets），以 `auto/*` 分支 + PR 自动合并方式进入 `main`——GITHUB_TOKEN 直推已被彻底移除。

拒绝候选：

```bash
python scripts/review_candidates.py --reject <candidate-id>
```

同一条命令可以用逗号一次拒绝多条。批准仍然一次只接受一条：它会改正式数据并触发构建与发布。

雷达会把已经拒绝过的发现以同一个文件名再送进 `data/candidates/`。再次拒绝对 `data/reviews/<candidate-id>-rejected.yaml` 是幂等的，不再抛出 `审核记录已存在`：

- 待审内容和已有拒绝记录一致（忽略 `review` 块）时，保留原来的审核记录，并删除这条重复候选。
- 内容已经变化时，在原记录旁边另存 `data/reviews/<candidate-id>-rejected-<token>.yaml`，原文件不动。
- 已有的 `*-approved.yaml` 仍然拒绝覆盖。不要把积压改成批量批准。

### 重跑尚未成功的 Review candidate

幂等拒绝已经在 `main`（#133）。`.github/workflows/review-candidate.yml` 只在 `main` 上由 `workflow_dispatch` 触发，并且要进入 `production` Environment。截至 2026-10-24，这次修复之后还没有成功的 Review candidate 运行。2026-10 的四次运行全部失败在批次里的第一个已拒绝 ID（`aimlapi-rejected.yaml`），后面的候选没有被处理；上一次成功仍是 2026-09-23。补跑只用 **reject**，不要改成 approve。

1. 打开 Actions → **Review candidate** → Run workflow，分支选择 `main`。
2. `decision` 选 `reject`。`candidate_id` 填仍在 `data/candidates/` 里的 ID，多个用逗号分隔，不要带 `.yaml` / `.json`。先用下面的 `--list` 取出当前文件名。不要把已经不在目录里的 ID 和仍在的 ID 放进同一次运行：脚本对缺失 ID 以失败退出，Actions 会在 `git commit` 之前停下，这次已经处理的拒绝不会被提交。
3. `production` Environment 如果要求审核人，先通过这次运行。工作流自己会开 PR 并合并；重复候选从 `data/candidates/` 消失，原来的 `*-rejected.yaml` 保持不变，尚未归档的候选进入 `data/reviews/`。
4. 等价的命令：

```bash
gh workflow run review-candidate.yml --ref main \
  -f decision=reject \
  -f candidate_id='id-one,id-two'
```

当前待审 ID 可以这样拼出来，再按需要删掉还不该拒绝的项：

```bash
python scripts/review_candidates.py --list
```

候选全部不在 `data/candidates/` 时，脚本会报告未找到并以失败退出。那表示这批已经清完，不必再跑。批准继续一次一条，单独 dispatch，`decision=approve`。

### 能力探测与审核

仓库管理员可在 GitHub Actions 的 **Capability probe candidates** 工作流中手动选择一个固定提供商和 `raw_http`、`openai_python`、`openai_node` 客户端，也可选择 `all`。工作流每周二 `03:17 UTC` 自动运行，并在 Job Summary 报告固定十项允许列表的 Secret 覆盖率；缺少凭据的项会明确列为跳过且不生成失败候选。每个 provider/tool 组合只发送一次可能计费的 API POST，SDK 自动重试被禁用，请在启用 Secret 前确认额度和成本。

探测只写入 `data/candidates/`，不会直接修改正式平台数据。每个候选只证明并提升一个工具，不能用 HTTP 探测替代 SDK 证明。人工核对候选后，在 `main` 分支运行 **Review candidate**，填写候选文件名（不含扩展名）并选择 `approve` 或 `reject`。批准成功的 live 探测会更新正式 YAML、连同已审核来源哈希（`.cache/hashes.json`）一并重新编译并提交；推送成功后工作流自动触发 `publish.yml` 生产发布，只有双节点公网 `release-id.txt` 核验通过后才会发送飞书上线通知。审批通过时的飞书卡片只说明生产发布已经触发，上线通知是另一张、在公网核验通过之后才发。拒绝候选同样会归档审核记录，并记录该来源版本已审，避免同一来源反复入队；已批准与已拒绝的候选都会带上 `github.actor` 审核记录并移入 `data/reviews/`。

能力状态含义：`claimed` 表示平台声称支持但尚无已核验证据；`documented` 表示官方文档已核验；`live` 表示一次真实 API 请求成功且协议响应有效。定时探测结果在人工批准前始终只是候选，不改变这些正式状态。

## 配置与密钥

密钥只能通过环境变量或 GitHub Secrets 提供。仓库不包含 Webhook、API Key 或 SSH 私钥的默认值。

主要变量：

- `DEEPSEEK_API_KEY`
- `SILICONFLOW_API_KEY`
- `MOONSHOT_KIMI_API_KEY`（能力探测；额度提取仍使用 `MOONSHOT_API_KEY`）
- `ALIYUN_BAILIAN_API_KEY`（能力探测；额度提取仍使用 `DASHSCOPE_API_KEY`）
- `GOOGLE_AI_STUDIO_API_KEY`
- `GROQ_API_KEY`
- `VOLCENGINE_API_KEY`
- `ZHIPU_AI_API_KEY`
- `OPENROUTER_API_KEY`
- `GMI_CLOUD_MINIMAX_API_KEY`
- `FEISHU_WEBHOOK_URL`
- `FEISHU_SECRET`

### 提取 / 检查失败告警

`check-monitor.yml` 在三类情况发飞书，都复用上面两个密钥，不新增通知服务：

- 监控文件本身不健康（发布停摆、`monitoring` 不是 ok）。
- `update.yml` 的提取或检查出现新的持续故障。编号只接受 `extract:` / `fetch:` / `call:` 加 24 位摘要，以及 `workflow:update.yml:execution|running|schedule`。
- 每个 UTC 日最多一张日报，汇总当时仍打开的上述编号。

即时卡片的去重没变：同一编号在从公开状态消失之前只发一次，消失后再次出现会重新告警。`extract` / `fetch` 还要同一来源连续失败满 `INCIDENT_ALERT_MIN_STREAK` 次（默认 2，允许 1–20）才发第一张。只失败一次的来源留在状态页上，并进入日报，不单独响铃。`call:` 和 `workflow:update.yml:` 看到就发，不受这个次数限制。

日报由 `INCIDENT_DIGEST` 控制，默认 `on`。设为 `off` 就停掉日报，不影响即时卡片。当天没有可列入的编号时不发。已经响过铃的编号当天再出现在日报里，不会因此再响一次。飞书发送失败时，即时卡片和日报各自最多再试 4 次，间隔 15 分钟，记在 `automation-state` 的 `history.extract_incident_alerts`（`open` 与 `digest`）。

不会发这两张卡片的情况：`pending_review`（已有待审提案）、`deferred`（等到下一允许时段）、`checks:paused`（未打开付费提取时的干跑）。延期会让 `update.yml` 以失败退出；这种暂停不发 `workflow:update.yml:execution`。这三项仍可以出现在状态页的 `active_incidents` 或来源摘要里。`discover.yml` 的运行问题也只留在状态页。

连续次数和日报开关都是仓库 Variables，不设就用默认值。密钥留空时卡片发不出去，检查监控作业会在各自 4 次尝试内失败，日志为 `INCIDENT_ALERT retry` 或 `INCIDENT_DIGEST retry`。本地验证不访问飞书：

```bash
python -m unittest tests.test_check_restoration tests.test_check_status -v
```

腾讯云部署还需要：

- `FREETOKEN_SSH_KEY`
- `FREETOKEN_KNOWN_HOSTS`
- `FREETOKEN_DEPLOY_HOST`
- `FREETOKEN_DEPLOY_USER`
部署账号应为受限的非 root 用户，并仅获得发布目录和受控容器重建权限。容器必须通过 Compose 重建，而不是仅重启；Docker 的目录绑定不会在普通重启时切换到新目录 inode。部署归档在 root 解压前强制限制：压缩包 ≤256MB、成员数 ≤30000、单文件 ≤64MB、解压总量 ≤1GB。每次发布通过公网核验 `release-id.txt` 与本次构建一致后才宣告成功；服务器保留最新两个回滚快照，更早的历史发布自动清理。

GitHub 的 `production` Environment 需要配置 `TENCENT_SSH_PRIVATE_KEY`、`TENCENT_KNOWN_HOSTS` 和 `TENCENT_DEPLOY_HOST`。服务器仅允许部署账号免密执行 root 拥有的 `/usr/local/sbin/deploy-freetoken`，该脚本会校验归档成员与资源上限、串行化发布并在健康检查失败时回滚。

依赖供应链由 Dependabot 每周跟踪 GitHub Actions 与 npm 依赖（`/site` 与 `/scripts/node`）；Python 依赖保持 hash 锁定并人工审核升级。

## 贡献新平台

1. 使用[新平台 Issue 模板](https://github.com/kimhero110/freetoken/issues/new?template=submit_platform.yml)提交官方来源。
2. 或在 `data/candidates/` 提交候选 YAML。
3. 正式平台数据必须通过 `python -m unittest discover -s tests -v`。

## License

[MIT](LICENSE)

## 成本预算工具

主站 `/cost/` 和 `/en/cost/` 提供本地月预算估算，支持缓存、峰谷价格、明确适用的免费余额和自填汇率。价格独立维护在 `data/pricing/pricebook.json`，经代码审查更新。数据规则、验证命令及评测站后续接入见 [成本计算器 V1](docs/cost-calculator-v1.md)。
