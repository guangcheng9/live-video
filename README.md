# live-video · 源聚合与监测

聚合点播与直播来源，保留来源和检测证据，生成客户端订阅与审计目录。

2026-12-10 起，当前来源统一分为 **聚合站**（从 `https://0.12yue.de5.net/` 读取并展开）和 **自动获取**（此前助手发现）。重复资源汇总到聚合站。聚合站仅导出完整读取、解析及结构校验通过的配置；自动获取须通过当轮访问、功能、媒体识别及短时解码，未通过者留在台账中说明原因。分类、准入规则及本轮实测见[两类来源与准入](docs/10-source-categories.md)。

```powershell
python scripts/refresh_source_catalog.py
python scripts/build_source_review.py --base-url http://127.0.0.1:18766/
python -m http.server 18766 --bind 127.0.0.1 --directory .work/source-review-20261209/final-report
```

本地报告为 `.work/source-review-20261209/final-report/index.html`；该目录的 `depot.json` 汇总两类入口，`automatic-box.json` 仅含当轮自动获取检测通过的站点和直播。夜神接入使用单仓 `box.json`：保留一份聚合完整配置的插件环境，再加入当轮通过的自动原生站；聚合配置仅完成结构验证，站内节目需要另行实播。

两类目录已通过 [2026-12-10 发布运行](https://github.com/guangcheng9/live-video/actions/runs/48496475180) 上线：北京时间15:35:22正式部署成功，15:35:44完成150个公开文件的逐一比对，云端250项测试通过。当前 `dist/` 仍是独立监测流水线的本地构建；查看本地两类目录请服务上面的 `final-report/`，公网目录以本站 `catalog-release.json` 清单为准。夜神已保存公网配置并完成强关重启验收，53个入口与公网一致，九组直播保留，点播与直播均有短时出画样本，详见[目录发布与接入验收](docs/12-catalog-release-acceptance-20261210.md)。

2026-12-09 的历史提取审计包含159个目录条目、3840条配置内部站点、136个规范化直接API、110份直播清单，旧发现归属仅保存在历史证据中，详情见[来源与测试覆盖审计](docs/09-source-coverage-audit-20261209.md)。发现数量不代表播放通过数量。

2026-12-09 的监测注册表共登记 **11 个来源**：5个原生点播、2个完整上游点播引用、1个启用的国内直播清单及3个停用的直播来源。该国内清单维护在 `config/live-domestic.m3u`，当时归一化为 **48 个频道条目、59 条候选线路**；这是历史监测输入，不是当前聚合目录总量或终端验收数量。原始 `iptv_org_cn` 大表以及 Andorra、Luxembourg 测试来源已停用。

国内清单保留 iptv-org/iptv、best-fan/iptv-sources、Guovin/iptv-api 的发现出处，并按频道身份人工核对。2026-12-09 15:23完成的本地双轮复测有38个频道条目、45条线路及非凡、最大2个点播站通过门禁，覆盖34个不同频道名称。早上45个频道条目、52条线路和5站通过的结果另作历史记录；魔都单集夜神出画同样是历史终端样本。这批历史本地结果不替代当前云端发布、终端验收或长期稳定性，详见[当日报告](docs/08-research-validation-20261209.md)。

原监测流水线登记非凡、百度、魔都、U酷、最大5个不依赖 JAR/JS 的 `type: 1` 原生 JSON API，其 `dist/box.json` 仍要求同一修订与网络连续两轮通过配置、分类、搜索、详情、解析、媒体和短解码。当前公网两类目录采用前述分类准入：聚合站保留结构校验通过的完整配置，自动获取使用当轮检测证据。API 返回正常或提取到 `.m3u8` 地址不能代替媒体、解码或终端实播；任何来源的少量样本也不能代表全站可播。

## 接入地址与当前边界

2026-12-10 新目录已上线。15:37—15:38获取的最终 `cloud-public` 公网快照与发布清单匹配；`box.json` 含53个入口，其中52个来自“X4采集安卓四 / 1”完整聚合配置，另有1个当轮自动检测通过的“360 资源”。这些入口包括豆瓣主页、本地媒体和备用站，53不是全部可播站点数；聚合部分仍以结构校验为准，节目实播另行记录。

| 本轮公网目录指标 | 数量与范围 |
| --- | --- |
| 多仓入口 | 51个，仅用于支持该格式的客户端 |
| 已解析直播清单 | 82份 |
| 统一直播分组 | 9组：央视、卫视、地方、体育、少儿、影视、港澳台、国际、其他 |
| 全局去重频道名称 | 32,931个名称 |
| 分组内频道条目 | 33,430项，同名跨组分别计数 |
| 候选线路 | 46,953条，聚合部分仅完成解析 |
| 当前自动通过线路 | 25条，仅代表当轮访问、媒体与短解码通过样本 |

夜神源选择器逐屏核对了53个入口，与公网名称完全一致；这不等于53站全部实播通过。夜神已短时播放360《我家有个孙悟空》、X4非凡《西游记86版》第1集；直播之江纪录、内蒙古卫视已出画。固定 `box.json` 与 `live.m3u` 在强关重启后保留，非凡分类正常、九组直播可见且内蒙古卫视再次出画，结果记录在[目录发布与接入验收](docs/12-catalog-release-acceptance-20261210.md)。[13:45 旧版本复测](docs/11-nox-published-validation-20261210.md)保留原2站、14线版本的配置持久化与短时播放基线，不沿用为新目录结果。

| 地址 | 用途 |
| --- | --- |
| [来源目录](https://guangcheng9.github.io/live-video/) | 查看两类来源、准入证据与限制 |
| [box.json](https://guangcheng9.github.io/live-video/box.json) | 当前夜神 TVBox 的配置地址；单份聚合完整配置加当轮自动通过站点，别名指向 `client-box.json` |
| [live.m3u](https://guangcheng9.github.io/live-video/live.m3u) | 夜神独立直播地址；统一分组候选清单，别名指向 `aggregator-live.m3u` |
| [depot.json](https://guangcheng9.github.io/live-video/depot.json) | 两类多仓入口，仅供支持 `urls` 格式的客户端；当前夜神不使用此入口 |
| [client-access.json](https://guangcheng9.github.io/live-video/client-access.json) | 单仓选择依据和其他完整配置切换地址 |
| [catalog-release.json](https://guangcheng9.github.io/live-video/catalog-release.json) | 本轮目录的生成时间、网络、文件大小与 SHA-256 |

历史基线：2026-12-09 15:12及12月10日13:45读取的旧公网版本为 `20261209T044902Z-977d2309`，含2个原生点播站和14条M3U线路。12月10日旧版本的非凡《西游记86版》第01集、内蒙古卫视及内蒙古蒙语卫视曾短时出画，百度“动作片”分类为空。这些记录对应旧订阅，当前目录版本与文件核对应使用 `catalog-release.json`。

夜神 TVBox 的“配置地址”填写本站 `box.json`，独立直播填写本站 `live.m3u`，保存后退出设置重载。配置解析失败也可能连带显示“直播源为空”。

历史接入问题包括未登记国内来源、完整上游引用没有适配进原生 `sites`，以及 qist 直接配置在该夜神中连接超时。当前夜神还不能解析本目录的 `urls` 多仓格式，因此采用单仓接入；其他客户端应独立验证。首页豆瓣推荐不能证明点播已可播放。旧问题与样本见[接入诊断](docs/06-client-compatibility.md)。

当前夜神客户端为 Android 7.1.2、型号 `SM-G955N`、包名 `com.github.tvbox.osc`、版本 `20251016-2311`。旧原生订阅的调试中，`filterable: 0` 导致首站未正确初始化，改为 `1` 后显示分类栏；原生 API 过滤父级分类后展示有实际影片的叶分类。新目录已完成固定入口保存、53入口展示、分类、所列播放样本与强关重启验收；其他影片、全部频道与长期稳定性仍需独立验证，APK 来源未核实。

2026-12-08 的国内直播终端历史抽测中，CCTV-2、CCTV-4、赤峰新闻综合曾出现画面；当时 CCTV-1 两次加载约10秒后超时并自动切台。这些记录只对应当时的临时配置与样本，不构成当前聚合目录的完整验收。

首发历史记录：2026-12-08 此夜神版本加载 12 条国外测试频道，Dudelange TV 和 eldo.TV 曾显示节目画面；不能据此确认本次国内频道或点播已通过终端验证。选择多仓上游时仍使用其完整配置，不会自动合并自有直播；其他客户端版本需独立验证。

## 本地开始

需要 Python 3.12+。两类目录的本地生成和预览命令见文首；以下命令运行独立监测流水线并生成 `dist/`，其产物与当前公网目录分别管理：

```powershell
$env:PYTHONUTF8 = "1"
python -m pip install -e .
python scripts/bootstrap_media_tools.py
python -m livevideo validate-config
python -m livevideo run --mode daily
python -m livevideo run --mode daily
python -m livevideo verify --dir dist
python -m livevideo serve --dir dist
```

Windows 工具准备脚本校验下载包 SHA-256，仅安装到 `.work/tools/bin`；其他系统可自行安装 FFmpeg/ffprobe 到 PATH。缺少媒体工具会报告 `unsupported/runtime_unsupported`，直播及原生点播均不能凭入口连通通过发布门禁。

媒体主机使用来源级 `media_allowed_hosts` 精确白名单，端口使用 `media_allowed_ports`，省略时仅允许80/443。新增非标准端口须明确登记；每次重定向、HLS变体、密钥、初始化文件和分片均重新检查主机、端口与 DNS 公网地址，连接固定到已校验 IP，继续拒绝私网和回环地址。

浏览器打开 [本地监测状态页](http://127.0.0.1:8765/)，可检查该 `dist/` 的 [box.json](http://127.0.0.1:8765/box.json) 和 [live.m3u](http://127.0.0.1:8765/live.m3u)。这些地址不代表已发布的两类目录。

上述监测流水线首次运行只有一轮证据，正式列表可能为空。相同线路与修订的 config、reachability、media、decode 须连续两轮通过，原生点播的 config、catalog、search、detail、resolve、media、decode 也须连续两轮通过。再次运行 daily 可积累下一轮证据，超时、403 或未覆盖项目不会补成通过。`dist/box.json` 只包含达到该门禁的站点，存在合格统一站点时才生成 `dist/vod.json`。

局域网电视需要用电脑的真实局域网地址重新生成订阅，再以 `--bind 0.0.0.0` 启动服务。仅改变监听地址不会改写已有订阅。操作和版本目录注意事项见[本地运行说明](docs/04-local-run.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [总体设计](docs/01-system-design.md) | 完整目标架构、当前实现边界、免费公网部署方案 |
| [数据与产物契约](docs/02-data-contracts.md) | 来源、检测、健康状态、静态产物与 CLI |
| [实施与验收计划](docs/03-implementation-plan.md) | 已完成验证、后续阶段与完整验收矩阵 |
| [本地运行说明](docs/04-local-run.md) | 安装、命令、订阅使用、诊断与真实抽检记录 |
| [云端部署说明](docs/05-cloud-deployment.md) | Actions、7 天状态恢复、Pages 发布开关和首跑步骤 |
| [客户端兼容验收](docs/06-client-compatibility.md) | TVBox、FongMi 与影视仓的差异、profile 和实播边界 |
| [来源地址与溯源台账](docs/07-source-provenance.md) | 聚合入口、点播 API、直播清单、发现仓库及热度/稳定性证据边界 |
| [2026-12-09 调研与验证](docs/08-research-validation-20261209.md) | 本轮 GitHub 调研、来源溯源、本地验证及公网只读快照 |
| [两类来源与准入](docs/10-source-categories.md) | 聚合站与自动获取的分类、证据和准入边界 |
| [旧版夜神公网复测](docs/11-nox-published-validation-20261210.md) | 2026-12-10 13:45旧订阅的配置持久化与短时播放基线 |
| [目录发布与接入验收](docs/12-catalog-release-acceptance-20261210.md) | 新两类目录的云端发布、公网文件核对及夜神验收结果 |

## 云端状态与后续

最终目录由 [运行48496475180](https://github.com/guangcheng9/live-video/actions/runs/48496475180) 发布，提交为 `b3d8a16`；北京时间15:35:22正式部署成功，15:35:44的 `Verify deployed catalog files` 完成全部公网文件核对。发布工作流先构建并上传目录，再由独立作业确认 Pages 产物可见、下载解包复核、部署并逐文件核对公网。

`cloud.yml` 按北京时间每两小时 :17运行，03:43额外深度抽检。`detect` 保留双轮健康监测和无URL状态快照；独立 `catalog` 作业重新获取来源、构建和校验两类目录，`publish` 只依赖 `catalog`，旧监测的空列表门禁不再阻断目录刷新。该定时编排已提交，后续实际轮次与终端长期表现仍需观察。目录构建要求至少一份聚合完整配置成功解析，自动来源按当轮证据与时效重新计算准入。

仓库变量 `ENABLE_PAGES_PUBLISH=true` 已写入并复核；手动 `publish_pages` 默认为false，该变量为true时不会被手动false覆盖。两条发布流程使用同一 `github-pages` 并发组。检测网络为 `cloud-public`，当前目录的生成时间、文件哈希和内容以 `catalog-release.json` 为准。

首发历史执行记录：[Validate](https://github.com/guangcheng9/live-video/actions/runs/47995802994)、[云端首轮](https://github.com/guangcheng9/live-video/actions/runs/47996173809)、[云端第二轮](https://github.com/guangcheng9/live-video/actions/runs/47996697116) 均成功。第二轮的静态包通过本地再次校验，保留 2 个版本；4 个配置读取通过，13 条候选中实际导出 11 条直播。该数量是当轮云端结果，不代表家庭网络长期可用。Cloudflare 双站、长期状态分支/CAS、公网自动回滚仍待实现；72 小时观察与实际电视验收仍待完成。该历史轮次尚无统一点播，仅通过多仓保留完整上游配置；这些记录不替代当前目录的发布与终端验收。

[首次发布](https://github.com/guangcheng9/live-video/actions/runs/47997812362) 的 detect、publish 和公网比对均成功。发布代码为 aea6454490b89854e420a58e7ed164fe6525bccd，版本为 20261208T055432Z-68bcd57a，保留 3 个版本；首发实际导出 12 条直播。状态报告只包含构建时证据，部署结论以独立发布日志和公网比对为准。

2026-12-08 本地云端准备验证：116 项 unittest 全部通过，包含真实本地 FFmpeg 媒体样本、跨运行状态恢复与公网文件比对的 mock 测试；配置校验和两份工作流 YAML 解析通过。实际健康快照导出后，177 个目标/网络摘要与原状态一致。本地结果与真实云端记录分开，均不代表电视已验收。

2026-12-09 早上的扩展校验：11项登记配置、154项测试通过；`local-public` 两轮（`20261209T012746Z-0fbab61d`、`20261209T013107Z-488e1548`）生成45个频道条目、52条线路和5站，夜神补证魔都单集实播。15:15—15:23重新从空状态双轮检测（`20261209T071533Z-0470b2fb`、`20261209T071908Z-798ca1de`），结果为38个频道条目、45条线路和2站，18个产物文件校验通过；154项测试本轮亦已通过。两批均为本地M3U注入、真实API/媒体探测，`last_published_at=null`，未将历史通过数沿用为当前结果。
