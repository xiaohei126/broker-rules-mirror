# Broker Rules Mirror

券商 / 金融服务分流规则的镜像，把域名规则和 IP 规则拆成独立文件，方便 Surge、Clash / mihomo 等客户端按需订阅。

## 归属与许可

- 规则数据来自 [forecho/broker-rules](https://github.com/forecho/broker-rules)（AGPL-3.0），初始来源为
  [Arthur-vx/broker-rules](https://github.com/Arthur-vx/broker-rules) 与
  [yeahwu/Rules-For-Quantumult-X](https://github.com/yeahwu/Rules-For-Quantumult-X)。
- 本仓库的修改：将 Surge 规则拆分为域名 / IP 两套产物、去重、转换为 Clash / mihomo 格式，
  修改日期 2026-11-22，修改者 xiaohei126。
- 本项目同样以 [AGPL-3.0](./LICENSE) 发布；每个产物头部都带有上游仓库、commit 与修改说明。

## 上游依赖链

```
phpmaple/broker-rules (2026-06-12 后未更新)
        └─> Arthur-vx/broker-rules (2026-06-19 后未更新)
                └─> forecho/broker-rules (2026-09-22 后未更新)
                        └─> xiaohei126/broker-rules-mirror（本仓库）
```

上游是“人工维护规则 + 手动触发构建”的模式，没有定时任务，因此券商规则从 2026-09-22 起没有再变过。
本仓库仍然每天检查上游；一旦上游恢复更新，会自动跟进。上游长期静态时，工作流会保持运行并保留最后一份可用规则，
不会因为 GitHub 的“60 天无活动自动停用定时任务”而失效。

## 产物

| 文件 | 客户端 | 用法 |
|---|---|---|
| `rule/domain.yaml` | Clash / mihomo | `behavior: domain` 的 rule-provider |
| `rule/ip.yaml` | Clash / mihomo | `behavior: ipcidr` 的 rule-provider |
| `rule/domain.list` | Surge、mihomo classical | `DOMAIN` / `DOMAIN-SUFFIX` 纯文本 |
| `rule/ip.list` | Surge、mihomo classical | `IP-CIDR,...,no-resolve` 纯文本 |
| `rule/upstream.json` | 工具 / 自查 | 上游 commit、日期、条数、产物哈希 |

## Surge

```
[Rule]
RULE-SET,https://raw.githubusercontent.com/xiaohei126/broker-rules-mirror/main/rule/ip.list,券商节点
RULE-SET,https://raw.githubusercontent.com/xiaohei126/broker-rules-mirror/main/rule/domain.list,券商节点
```

`ip.list` 每行都带 `no-resolve`，两条规则的先后不影响结果。若想减少对本地 DNS 的依赖，也可以把
`domain.list` 放在 `ip.list` 前面。策略组名 `券商节点` 换成你自己的即可。

## Clash / mihomo

```yaml
rule-providers:
  broker_domain:
    type: http
    behavior: domain
    format: yaml
    interval: 43200
    url: https://raw.githubusercontent.com/xiaohei126/broker-rules-mirror/main/rule/domain.yaml
    path: ./ruleset/broker_domain.yaml

  broker_ip:
    type: http
    behavior: ipcidr
    format: yaml
    interval: 43200
    url: https://raw.githubusercontent.com/xiaohei126/broker-rules-mirror/main/rule/ip.yaml
    path: ./ruleset/broker_ip.yaml

rules:
  - RULE-SET,broker_domain,券商节点
  - RULE-SET,broker_ip,券商节点,no-resolve
```

`ip.yaml` 只放 CIDR，`no-resolve` 写在外层 `RULE-SET` 规则上；域名规则建议排在 IP 规则之前。

如果你的客户端只支持 `classical`，也可以直接订阅两个 `.list` 文件（`format: text`）；
`.list` 还包含 `DOMAIN-KEYWORD`，而 `domain.yaml`（`behavior: domain`）无法表达关键词，当前上游关键词为 0 条。

### jsDelivr 备选

raw 访问不稳时，把 `https://raw.githubusercontent.com/xiaohei126/broker-rules-mirror/main/`
换成 `https://cdn.jsdelivr.net/gh/xiaohei126/broker-rules-mirror@main/`。
需要可复现版本时，把 `@main` 换成 `rule/upstream.json` 里记录的上游 commit 或本仓库 commit。

## 自动更新

- 每天 20:30 UTC（台北时间次日 04:30）检查上游；只有内容变化才产生 commit。
- 上游按 commit SHA 固定下载，失败自动回退 jsDelivr 同一版本，不会把旧版本当新版本发布。
- 写文件前校验：上游名称、头部计数、最小条数、未知规则类型、规则数量异常下降；任一失败都不覆盖现有产物。
- 生成后由 `scripts/validate.py` 再做一次结构校验，通过才提交。
- 仓库 35 天没有提交时写一次心跳文件，避免 GitHub 停用定时任务。
- 上游超过 30 天未更新时创建 issue `[watch] 上游规则停更`，恢复后自动关闭。

## 自己补充规则

上游停更期间，可以在 `source/custom.list` 里按同样语法补充域名（只允许 `DOMAIN`、`DOMAIN-SUFFIX`、`IP-CIDR,...no-resolve`），
下次运行会与上游合并后统一去重。文件不存在时不生效。

## 本地运行

```bash
python3 scripts/split.py          # 拉取上游并生成 rule/ 产物
python3 scripts/validate.py       # 校验产物结构与哈希
python3 scripts/split.py --force  # 确认规则数量下降属于预期时使用
```
