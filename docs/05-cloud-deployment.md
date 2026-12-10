# 云端部署与接入说明

2026-12-10，部署实现已更新至提交 `54aca0b`。当前默认发布内容为两类来源目录：`cloud.yml` 的独立 `catalog` 作业负责刷新、构建和校验，`publish` 只依赖该作业；旧 `detect` 的双轮检测失败不会阻止目录作业执行或使已通过的目录发布被跳过。手动目录发布另有 `publish-catalog.yml`，按 `build → publish` 分作业运行。代码、artifact 上传、Pages 部署和公网逐文件比对是不同阶段，须分别查看结果；此处说明已提交的实现，不作为第二次目录发布成功的记录。

下表保留 2026-12-09 的历史快照，其中“未推送、未发布、待验收”仅描述当时状态，不能代替当前部署记录。

| 项目 | 状态（2026-12-09） |
| --- | --- |
| 实现 | Actions 校验、云端检测、短期状态恢复、可选 Pages 发布的配置与脚本已准备 |
| 本地验证 | 154项测试、11项登记配置校验通过；15:23本地复测第二轮有38个频道条目、45条线路及非凡/最大2站合格；早上45条目/52线路/5站为另一时段历史记录，见[本轮报告](08-research-validation-20261209.md) |
| GitHub | Validate、旧版检测、首发与公网文件复核有历史成功记录；新版双轮门禁尚未在 Actions 执行 |
| 公网 | 北京时间2026-12-09 15:12:14—15:12:16只读快照为 `20261209T044902Z-977d2309`：配置含2个原生点播站、1个直播组，健康报告记载导出14条M3U线路；此次未逐文件按字节比对或完成终端验收。本地5站、52线路扩展仍未推送、未发布，本轮仅继续本地验证和调研。127.0.0.1 staging 地址仅可本机/临时 Nox 转发访问 |
| 客户端 | 夜神 TVBox `20251016-2311` 中曾实播本地 staging 的魔都单集；本轮直播换台及其余点播站尚未终端验收 |

首个云端闭环采用 GitHub Actions 计算、GitHub Pages 承载小体积静态订阅，无需先租常驻服务器。Cloudflare 双站部署、长期状态分支和公网自动回滚仍属后续阶段。平台免费边界和网络可达性应在真实账户与电视网络验收，不承诺永久免费或国内线路稳定。

## 1. 文件与运行边界

| 文件 | 用途 |
| --- | --- |
| .github/workflows/ci.yml | push、PR 与手动运行测试和配置校验；不采集真实来源、不部署 |
| .github/workflows/cloud.yml | 默认分支定时或手动运行；旧 detect 与目录 catalog 独立执行，publish 依赖 catalog |
| .github/workflows/publish-catalog.yml | 手动发布两类来源目录；build 完成后，独立 publish 校验 artifact、部署并复核公网 |
| scripts/cloud.py | 构造 Pages base URL、恢复历史、导出安全快照、发布后读取复核 |
| scripts/catalog_site.py | 构建目录站点和兼容别名，校验发布清单及全部文件，部署后逐文件按字节比对 |
| scripts/catalog_client.py / scripts/catalog_live.py | 生成单仓兼容配置及分组直播候选清单，保留来源和检测范围 |
| scripts/wait_pages_artifact.py | 部署前确认当前运行指定的 github-pages artifact 已可从 API 读取且未过期 |
| src/livevideo/cloud_state.py | 限制 artifact 来源、路径、体积和健康快照内容 |
| requirements-ci.txt | 固定本阶段 PyYAML 运行版本；不是完整构建环境锁文件 |

Actions 当前运行器设为 ubuntu-24.04，Python 为3.12，FFmpeg从runner Ubuntu软件源安装。`cloud.yml` 的旧 detect 超时90分钟，catalog 超时60分钟，publish 超时30分钟；独立 `publish-catalog.yml` 的 build 超时60分钟、publish 超时20分钟。Action 使用固定完整 commit SHA；2026-12-08 曾通过官方仓库 git ls-remote 核对所选版本，未将标签称为最新版本。上表154项测试与 staging 双轮为历史验证，当前检查结果以对应提交的工作流和测试记录为准。

## 2. 调度和检测

cloud.yml 默认配置 UTC cron：

| 计划 | Asia/Shanghai 时间 | 模式 |
| --- | --- | --- |
| 17 */2 * * * | 每天 00:17、02:17 至 22:17，共 12 次 | light |
| 43 19 * * * | 每天 03:43，额外 1 次 | daily |

合计计划 13 次/日；不是硬实时执行承诺。GitHub 官方说明 schedule 可能延迟或被丢弃，公开仓库长期无活动还可能停用，见文末一手资料。可在 Actions 的 Cloud monitor 手动补跑；模式可选 daily/light。

旧 `detect` 顺序：依赖及媒体工具安装 → 测试 → 配置校验 → base URL → artifact 恢复 → 连续两轮独立 `collect` → `check-usable` → `build` → verify → 导出健康快照与成功构建。检测 job 仅有 contents:read、actions:read，checkout 不保留 Git 凭据；GitHub token 仅传给状态恢复步骤。它继续保存旧健康状态和 `release-site`，但不再决定目录发布能否执行。

旧检测作业先执行两轮独立 `collect`，每轮有不同 run ID，并共享恢复后的健康快照；随后 `check-usable` 确认启用服务有合格条目，再构建并校验。任一启用的原生点播或直播服务无合格站点/频道时，门禁停止该作业的构建，但已产生的健康快照仍导出，供下一轮恢复。全部相关来源主动禁用或只有 reference 配置时允许维护性空配置。此门禁不阻止独立 `catalog` 及其发布链路。
云端显式使用 --network cloud-public --probe-id github-actions；不会将本地 local-public 结果改名当作云端证据。两轮须对同修订、同网络的必需阶段各自取得连续通过；直播需 config/reachability/media/decode，原生点播需 config/catalog/search/detail/resolve/media/decode。轻量抽样不证明整份列表全部可用。

独立 `catalog` 顺序：安装依赖和媒体工具 → 测试 → 配置校验 → base URL → `refresh_source_catalog.py --network cloud-public --budget-seconds 2100` → `catalog_site.py build` → `catalog_site.py verify` → 上传 `catalog-site`。该刷新没有沿用旧 detect 的双轮连续计数：聚合来源要求完整结构解析和快照校验；自动来源须完成各自当前访问、功能、媒体和短解码阶段，并在构建时重新检查24小时证据有效期。自动通过 API 为零时不会补入旧成功站；兼容单仓仍可保留已通过结构校验的一份聚合配置，不能由此称其全部站点已可播。

`publish-catalog.yml` 可选择实时刷新，或导入本仓库 GitHub Release 下的目录 ZIP。填写 `catalog_asset_url` 时必须同时填写 SHA-256，导入会检查来源、哈希和解压路径。导入包保留原检测网络与时间，构建仍重算准入；不能将旧包重新标记为本轮云端实测。该手动工作流不使用 `publish_pages` 或 `ENABLE_PAGES_PUBLISH` 开关，触发本身即请求发布。

## 3. 跨次状态和失败处理

`cloud.yml` 分别保存下列 artifact，保留 7 天：

| artifact | 内容 | 恢复规则 |
| --- | --- | --- |
| health-state | 单文件 health-snapshot.json；连续计数、阶段证据、到期时间和去重记录 | 本工作流、同仓库、默认分支、schedule/workflow_dispatch、已完成 success/failure 的最近可用记录 |
| release-site | verify 通过的 dist 静态文件 | 同上；重新校验 manifest、路径、哈希和 base URL 后才作为构建历史使用 |
| catalog-site | 独立 catalog 作业本轮 verify 通过的两类来源 Pages 根目录 | 本次运行的 publish 下载并重新 verify；不是旧健康状态或旧 release-site 的替代品 |

旧 detect 的历史恢复会排除当前运行；PR、fork 仓库、其他分支和未完成的运行不能提供该健康恢复状态。检测构建被门禁拒绝时，若 collect 已生成有效健康状态，仍可保存本轮失败证据；不能将上一次站点伪装成本轮构建成功。health-state 中不上传 sources.json、candidate.json、原始来源缓存、媒体片段、日志或工具。

健康快照拒绝 URL 文本、请求头/凭据类字段和非有限数值；重复的 current networks 视图可以省略，完整 revisions 证据、计数和去重记录仍保留。ZIP 拒绝越界路径、重复文件和符号链接。状态文件限 2 MiB；站点/ZIP 分别受项目预算与下载解压限额约束。历史增长超限、损坏或 API 下载失败会阻止当前任务继续；不会静默把异常状态当作健康。此时应检查报告，调整有测试依据的保留策略或升级长期状态存储，再补跑。

artifact 到期、被删除或停跑超过保留期后，允许从空健康状态开始；过期证据本身也会重新积累连续计数。该方案用于云端首跑和观察阶段，不替代长期审计存储。sources 缓存不跨次上传，所以上游拉取失败时，本轮不能使用上一运行的来源缓存回退；会按现有门禁失败或生成维护状态。

release-site 是最近校验过的构建结果，不等于最近已经线上发布的结果。保留该 artifact 可延续版本目录和下降门禁；缺失时无法保证此前发布版本的旧路径仍被保留。已取得历史包但哈希损坏或 base URL 不匹配时，会停止本轮构建。修改部署域名/路径后，应先明确保留旧站点的迁移方式，再手动清理或重建对应历史包。若已存在正式用户且历史 artifact 缺失，应先恢复已发布站点备份再发布；本 MVP 还没有自动从线上补齐历史的能力。

目录发布不从 `release-site` 恢复旧 `dist`。`cloud.yml` 的 publish 下载本次 `catalog-site` 并重新校验，然后上传 `github-pages`；独立 `publish-catalog.yml` 在 build 作业上传 `github-pages`，后续 publish 下载该包、解开 `artifact.tar` 并再次校验。两条链路都使用上传步骤返回的准确 artifact ID，调用 `wait_pages_artifact.py` 确认当前仓库、当前运行中该 ID 的名称为 `github-pages` 且未过期；最多检查6次，间隔5秒，401/403立即报权限错误。就绪检查失败会在部署前停止，不能仅凭上传步骤成功断言 Pages 已能读取文件。

## 4. 首次接入 GitHub

1. 将本项目放进用户自己的 GitHub 仓库默认分支。当前 origin 已绑定 https://github.com/guangcheng9/live-video.git；不要将 .work、dist、state-artifact 或私有 token 提交。首次公开前检查 config/sources.yaml，因为登记的订阅地址和可用公开输出本就会对仓库或站点访问者可见。
2. 开启 Actions，等待 Validate 通过。先手动运行 Cloud monitor，mode=daily，保持 publish_pages=false，不设置 ENABLE_PAGES_PUBLISH。旧 detect 与目录 catalog 会分别运行；mode 仅控制旧 detect 的采集范围。
3. 下载本轮 `catalog-site`，查看 `index.html`、`source-catalog.json`、`client-access.json` 和直播台账，检查来源、cloud-public、证据时间、候选与实测边界及失败原因。`release-site`、`health.json` 和双轮记录属于旧 detect 的独立结果，不能据它们判定新目录已构建或发布。
4. 开启仓库 Settings → Pages → Build and deployment → Source → GitHub Actions；确认 github-pages environment 允许默认分支部署。
5. 设置实际 base URL。标准项目站点可以不设 PUBLIC_BASE_URL，默认推导为 https://<owner>.github.io/<repo>/；若仓库名为 <owner>.github.io，则为域名根。自定义域名/路径需设置仓库变量 PUBLIC_BASE_URL，填写完整无凭据 HTTPS 地址并以 / 结束。企业版非 github.com 域名需单独适配，当前不推定支持。
6. 手动运行 Cloud monitor，选择 publish_pages=true；也可直接运行 Publish two-category source catalog。前者的 publish 仅依赖 catalog，旧 detect 失败时仍可发布合格目录；后者 build 完成后由独立 publish 继续。检查 artifact readiness、重新 verify、Pages 部署及公网逐文件比对各步骤。Cloud monitor 整体因 detect 标记失败时，也须单独查看 catalog/publish 是否成功，不能只凭整次运行的图标判断目录状态。
7. 公网复核成功后，检查订阅地址、进行 72 小时观察；需要持续发布时，再将仓库变量 ENABLE_PAGES_PUBLISH 设置为字符串 true。不需要持续发布时删除该变量或改为 false。该变量为 true 时，手动运行的 false 输入不会覆盖它。

仓库 Pages 设置必须完成；Cloud monitor 还需显式发布开关，独立 Publish two-category source catalog 则由手动触发请求发布。只生成构建 artifact 不会更新公网订阅。公开/私有仓库和账户套餐的 Pages 可用性、Actions 存储费用应按实际账户核实。定时检测保存 artifact 也有存储开销，应查看 Actions 使用量；7 天自动过期不是无限免费存储承诺。

## 5. 发布结果与订阅

**首发历史地址**为 https://guangcheng9.github.io/live-video/ ，2026-12-08 首次真实发布和公网复核成功。该首发版本的直播样本来自 Andorra 与 Luxembourg；它不代表当前国内频道和原生点播的公网数量或验收状态。旧单轮构建 `20261208T182940Z-524db0eb` 发布空 `box.json` 是历史故障；北京时间2026-12-09 15:12:14—15:12:16只读读取 `current.json`、`box.json`、`health.json` 时，公网已为 `20261209T044902Z-977d2309`，生成于北京时间12:49:36，配置有2个原生点播站（百度、非凡）和1个直播组，健康报告记载导出14条M3U线路。证据保存在本地 `.work/continuation-20261209/before-{current,box,health}.json`；此次没有逐文件按字节比对，不构成完整公网或终端验收。该历史记录当时注明提交 `df0c391` 的空服务拦截及扩展未推送、仅继续本地验证和调研；它不是当前代码状态。不得将 staging `20261209T013107Z-488e1548` 的45个频道条目、52条线路、5个站点表述成公网现状。

采集入口、发现仓库、媒体地址及溯源缺口见[来源地址与采集溯源台账](07-source-provenance.md)。

发布后将实际站点根地址拼接以下文件，再按[客户端验收](06-client-compatibility.md)接入：

| 文件 | 导入位置和用途 |
| --- | --- |
| box.json / vod.json / client-box.json | 当前目录的兼容单仓配置，三者内容一致；保留一份完整聚合配置的插件上下文，前置当轮通过的自动原生 API，并引用统一直播清单 |
| client-access.json | 兼容单仓所选配置、实际站点数、检测范围及其他完整配置的手工切换地址 |
| depot.json / aggregator-depot.json | 支持 urls 多仓格式的客户端使用；当前夜神 TVBox 采用 box.json 单仓入口，不把全部仓库插件配置混成一个站点列表 |
| live.m3u / aggregator-live.m3u | 当前目录统一分组的直播候选清单，两者内容一致；候选总数不等于已实播数量 |
| automatic-box.json / automatic-vod.json / automatic-live.m3u | 当前准入通过的自动获取子集；证据过期或失败项不在重新构建时保留 |
| aggregator-live-inventory.json | 直播分组、频道名、分组内频道条目、候选线路及来源证据；目录统计不等于夜神实显数 |
| source-catalog.json / source-review.json / index.html | 两类来源的维护者台账与报告，不作为播放器配置 |
| catalog-release.json | 当前目录全部发布文件的路径、大小、SHA-256、base URL 和检测网络，用于本地及公网复核 |

旧 `dist` 的 `current.json`、`health.json`、`live-primary.m3u` 和 `live.txt` 属于历史流水线输出，当前目录构建不保证继续生成这些文件。发布与数量应依据本次 `catalog-release.json` 及其清单，不应继续用旧 `current.json` 判断目录是否上线。两类来源的早期本地快照与服务命令保留在[两类来源与准入](10-source-categories.md)；其“尚未发布”描述仅对应该文档的历史检测轮次。

publish job 仅授予本阶段所需的 contents:read、actions:read、pages:write、id-token:write；不授予仓库内容写入。部署后的 `catalog_site.py verify-public` 先校验本地 manifest 及 base URL，再按字节读取比对 `catalog-release.json` 和其中每个文件，不只抽查 box/live 入口。读取错误或内容不一致最多尝试三次，仍失败则标记工作流失败。部署动作已经发生时，此失败不能保证线上旧版本仍在；当前没有公网自动回滚，应查看 Pages 部署记录并人工恢复明确的旧站点包。不要将“本地构建失败保留旧目录”描述为“线上部署可自动回滚”。

没有电视时，云端可以验收配置、媒体样本和公网文件内容；家庭网络、播放器的插件运行和真实音画仍需设备。未完成这些验收前，报告不能声明 TVBox/FongMi/影视仓已兼容。

当前单仓配置不拼接其他聚合配置的插件站点。选择 `client-access.json` 中另一份完整配置时，客户端使用该来源自己的全局 spider、解析和规则；独立直播栏仍可填写本站 `live.m3u`。上游 JAR、JS 和媒体地址可达性仍受客户端及实际网络影响，结构解析不代替终端实播。自动证据24小时有效期在每次重建时重算，已发布静态文件不会自行删除过期条目，需持续刷新发布。

## 6. 后续升级门槛

- 目录扩展先完成本轮真实 Actions 刷新构建、非空订阅公网复核和终端试播，再扩大来源；旧 detect 的双轮连续计数与72小时观察仍分别记录。
- 需要保留正式历史、长期计数或多写入者时，实现可信状态分支/CAS及恢复日志。
- 需要第二域名时，分别以 Cloudflare 和 Pages 的 base URL 构建、校验和记录部署；不能直接复用含另一域名的 dist。
- 需要真实终端证据时，记录 APK 版本、设备和家庭网络，按独立 profile 验收。

## 7. 真实云端记录

以下运行是已记录的历史事实；2026-12-10 提交 `54aca0b` 增加的独立目录作业和 artifact readiness 处理不自动构成发布成功证据。目录新一轮结果应以对应 Actions 运行、Pages 部署、`verify-public` 及终端报告分别补充，本节未预填第二次目录发布结论。

2026-12-08 历史运行记录（当时新版云端双轮尚未执行）来自 guangcheng9/live-video 仓库：

| 运行 | 结果与证据 |
| --- | --- |
| [Validate 47995802994](https://github.com/guangcheng9/live-video/actions/runs/47995802994) | push 触发，Linux 测试和配置校验成功 |
| [Cloud monitor 47996173809](https://github.com/guangcheng9/live-video/actions/runs/47996173809) | 首轮 daily，4 个来源配置通过，13 条候选，12 条媒体识别通过；推荐 0 条，符合首次计数门禁 |
| [Cloud monitor 47996697116](https://github.com/guangcheng9/live-video/actions/runs/47996697116) | 第二轮 daily，日志确认 health_state=true、release_site=true；4 个来源配置通过，实际导出 11 条 M3U 线路；静态包再次 verify 成功并保留 2 个版本 |
| [Cloud monitor 47997812362](https://github.com/guangcheng9/live-video/actions/runs/47997812362) | 代码 aea6454490b89854e420a58e7ed164fe6525bccd 的首次发布；detect、publish 和公网复核均成功；实际导出 12 条 M3U 线路，保留 3 个版本 |

前两轮均为 cloud-public / github-actions 证据，未开启 publish。第二轮 manifest 的 base_state_revision 指向首轮；不能把云端抽样通过视为家庭网络、电视、长时间播放或 72 小时稳定性验收。静态报告仅记录构建证据，last_published_at=null 和 build_mode=local_artifacts 不能作为公网发布结论，应查独立 publish job 和公网读取复核。

首次发布的 release_id 为 20261208T055432Z-68bcd57a，云端日志确认 public_files_verified=16、terminal_verified=false。本机再次下载该轮静态包，校验 3 个历史版本，并对全部 16 个当前版本与根入口文件按字节读取比对成功。仓库变量 ENABLE_PAGES_PUBLISH=true 已于北京时间 2026-12-08 13:59:26 写入并 GET 复核；后续定时检测成功后会发布。自然 schedule 首次触发尚未观察，不能把手动成功当作定时触发验收。停止持续发布可将该变量改为 false 或删除。

## 8. 官方依据

2026-12-08 通过 GitHub 官方文档与官方 Action README 核对（当前配置不依赖新可选 timezone 字段）：

- [Actions 触发事件与 schedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
- [Artifacts REST API 与读取权限](https://docs.github.com/en/rest/actions/artifacts?apiVersion=2022-11-28)
- [download-artifact v6 的跨运行下载](https://github.com/actions/download-artifact/tree/v6.0.0)
- [upload-artifact v5 的隐藏文件与保留期](https://github.com/actions/upload-artifact/tree/v5.0.0)
- [Pages 自定义工作流与发布权限](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
- [Actions 计费与存储](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

这些资料用于确认平台能力和限制，不能替代本项目在真实账户、Linux runner、实际域名和电视上的验收。
