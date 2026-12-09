# live-video · 源聚合与监测

登记少量点播与直播来源，聚合检测，生成自己的订阅和健康报告。

2026-12-09 当前共登记 **11 个来源**：5个原生点播、2个完整上游点播引用、1个启用的国内直播清单及3个停用的直播来源。国内频道统一维护在 `config/live-domestic.m3u`，归一化后为 **48 个频道条目、59 条候选线路**；该数量包含不同版本频道与备用线路，不是正式发布或终端验收数量。原始 `iptv_org_cn` 大表以及 Andorra、Luxembourg 测试来源已停用。

国内清单保留 iptv-org/iptv、best-fan/iptv-sources、Guovin/iptv-api 的发现出处，并按频道身份人工核对。2026-12-09本地两轮真实探测在最新精确媒体白名单下，45个频道条目、52条线路通过当前连续证据门禁；TVBox夜神现场已确认原生站点列表和魔都《西游记续集》第01集实际出画。本地结果不替代本次云端发布和公开订阅加载验收，也不承诺所有节目长期稳定。

点播登记非凡、百度、魔都、U酷、最大5个不依赖 JAR/JS 的 `type: 1` 原生 JSON API。配置、分类、搜索、详情、播放地址解析、媒体识别和短时解码须在相同修订与网络下连续两轮通过，才进入自有 `box.json`。API 返回正常或提取到 `.m3u8` 地址都不足以通过门禁；每站只抽检一个媒体样本，其他影片和终端实播单独验收。qist、高天流云继续作为完整上游引用，不计入这5个统一站点。

## 接入地址与当前边界

| 地址 | 用途 |
| --- | --- |
| [状态页](https://guangcheng9.github.io/live-video/) | 查看当轮健康结果与限制 |
| [box.json](https://guangcheng9.github.io/live-video/box.json) | TVBox 的“配置地址”首选单仓；通过门禁后的构建会写入原生点播与国内直播，公网内容以状态页所示版本为准 |
| [depot.json](https://guangcheng9.github.io/live-video/depot.json) | 仅供支持 `urls` 多仓格式的客户端使用，包含自有入口及两份完整上游点播配置 |
| [live.m3u](https://guangcheng9.github.io/live-video/live.m3u) | M3U 直播订阅 |
| [live.txt](https://guangcheng9.github.io/live-video/live.txt) | 支持该方言的 TXT 直播订阅 |

本次扩展和发布防护修复尚未完成公网及终端验收，地址保持不变。使用前先核对状态页的版本、检测时间及实际站点和频道数量；本地配置数量不能证明公网已更新。

TVBox 的“配置地址”填写 `box.json`，保存后退出设置重载。如需独立直播，填写本站 `live.txt` 或客户端支持的 `live.m3u`；不要把 `box.json`、`depot.json` 填入直播栏。配置解析失败也可能连带显示“直播源为空”。

此前只有国外直播，是因为没有登记国内来源；此前点播为空，是因为 qist 和高天流云仅作为多仓中的完整上游引用，尚未适配进自有 `sites`。本次增加可独立检测的原生 API。qist 直接配置在当前夜神中连接超时，保留为参考，不再作为已验证可用的接入指引。首页豆瓣推荐不能证明点播已可播放。详见[接入诊断](docs/06-client-compatibility.md)。

当前夜神客户端为 Android 7.1.2、型号 `SM-G955N`、包名 `com.github.tvbox.osc`、版本 `20251016-2311`。原生站点 `filterable: 0` 导致首站未正确初始化，改为 `1` 后已显示分类栏；原生 API 同时过滤父级分类，只展示有实际影片的叶分类，避免点进目录型分类后出现空列表。已短时验证“西游记86版”25 集详情及第 01 集播放；全部频道、其他影片与长期稳定性尚未验收，APK 来源未核实。

2026-12-08 的国内直播终端历史抽测中，CCTV-2、CCTV-4、赤峰新闻综合曾出现画面；当时 CCTV-1 两次加载约10秒后超时并自动切台。这些记录只对应当时的临时配置与样本，不构成本次48个频道条目和5个点播站点的完整验收。

首发历史记录：2026-12-08 此夜神版本加载 12 条国外测试频道，Dudelange TV 和 eldo.TV 曾显示节目画面；不能据此确认本次国内频道或点播已通过终端验证。选择多仓上游时仍使用其完整配置，不会自动合并自有直播；其他客户端版本需独立验证。

## 本地开始

需要 Python 3.12+。在项目目录中执行：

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

浏览器打开 [本地状态页](http://127.0.0.1:8765/)。订阅为 [点播多仓](http://127.0.0.1:8765/depot.json)、[自有聚合入口](http://127.0.0.1:8765/box.json)、[直播 M3U](http://127.0.0.1:8765/live.m3u) 和 [直播 TXT](http://127.0.0.1:8765/live.txt)。

首次运行只有一轮证据，正式列表可能为空。相同线路与修订的 config、reachability、media、decode 须连续两轮通过，原生点播的 config、catalog、search、detail、resolve、media、decode 也须连续两轮通过。再次运行 daily 可积累下一轮证据，超时、403 或未覆盖项目不会补成通过。`box.json` 只包含达到门禁的站点，存在合格统一站点时才生成 `vod.json`。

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

## 云端状态与后续

仓库 [guangcheng9/live-video](https://github.com/guangcheng9/live-video) 已绑定并完成历史推送。仓库变量 ENABLE_PAGES_PUBLISH=true 已写入并复核。本地待推送工作流先连续执行两轮采集，再检查启用的原生点播、直播是否分别至少有一个合格站点和频道；通过后才构建并发布。任一启用服务为空时停止发布并保留已生成的健康快照，避免用空订阅覆盖公网。全部主动停用或只有 reference 的配置允许维护性撤回。源码的 publish_pages 输入仍默认为 false，该变量为 true 时不会被手动 false 覆盖。北京时间每两小时 :17 检测，03:43 额外深度抽检；旧版已存在定时执行记录，但新版编排尚未运行。检测采用 cloud-public 网络记录，跨运行只上传无 URL 的健康快照与已校验静态站点，不上传来源缓存。

首发历史执行记录：[Validate](https://github.com/guangcheng9/live-video/actions/runs/47995802994)、[云端首轮](https://github.com/guangcheng9/live-video/actions/runs/47996173809)、[云端第二轮](https://github.com/guangcheng9/live-video/actions/runs/47996697116) 均成功。第二轮的静态包通过本地再次校验，保留 2 个版本；4 个配置读取通过，13 条候选中实际导出 11 条直播。该数量是当轮云端结果，不代表家庭网络长期可用。Cloudflare 双站、长期状态分支/CAS、公网自动回滚仍待实现；72 小时观察与实际电视验收仍待完成。该历史轮次尚无统一点播，仅通过多仓保留完整上游配置；本次修复需以新的构建、发布和终端记录验收。

[首次发布](https://github.com/guangcheng9/live-video/actions/runs/47997812362) 的 detect、publish 和公网比对均成功。发布代码为 aea6454490b89854e420a58e7ed164fe6525bccd，版本为 20261208T055432Z-68bcd57a，保留 3 个版本；首发实际导出 12 条直播。状态报告只包含构建时证据，部署结论以独立发布日志和公网比对为准。

2026-12-08 本地云端准备验证：116 项 unittest 全部通过，包含真实本地 FFmpeg 媒体样本、跨运行状态恢复与公网文件比对的 mock 测试；配置校验和两份工作流 YAML 解析通过。实际健康快照导出后，177 个目标/网络摘要与原状态一致。本地结果与真实云端记录分开，均不代表电视已验收。

2026-12-09 本次扩展的本地校验：11项登记配置通过 validate-config，154项自动化测试通过，包含点播媒体门禁、来源级端口约束、抽样轮换和空服务发布拦截。`local-public` staging 的两轮采集（`20261209T012746Z-0fbab61d`、`20261209T013107Z-488e1548`）第二轮生成45个频道条目、52条线路、5个连续两轮通过门禁的点播站；夜神中仅补证魔都单集实播。该版本 `last_published_at=null`，base URL 为本机 `127.0.0.1:18766`；双轮 GitHub Actions、公网扩展产物及其余站点/频道实播仍待验证。
