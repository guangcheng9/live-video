# live-video · 源聚合与监测

登记少量点播与直播来源，聚合检测，生成自己的订阅和健康报告。

本次国内直播由两部分组成：`iptv_org_cn` 按频道与媒体域名筛选；维护者在 `config/live-domestic.m3u` 独立编写 CCTV-2、CCTV-4 亚洲高清的频道元数据，保留 best-fan/iptv-sources 发现出处并抽帧核对台标。另加入 CCTV-4 欧洲版与湖南卫视候选。当前共登记 8 个来源，Andorra、Luxembourg 两个国外测试来源已停用。

2026-12-08 扩展前的本地轮次曾取得 14 个频道、21 条候选线路，并有 12 条通过媒体识别与短解码；这些是扩展前记录，不是当前最终导出数量。央视全套、各省卫视和最终云端结果仍待验证，湖南卫视 4K HEVC 线路在旧设备上可能播放不流畅。

点播新增不依赖 JAR/JS 的 `type: 1` 原生 JSON API。分类、搜索、详情、播放地址四阶段须连续两轮通过才可进入自有 `box.json`；`native_bdzy` 曾搜索返回 403，当轮不进入正式站点，最新本地两轮已恢复并通过 API 门禁。夜神已验证 `native_ffzy` 的分类、搜索、详情，并观察到 `ffm3u8` 第 01 集画面及音视频首帧解码；本次公网发布仍待验证。首发云端记录保留于文末。

## 接入地址与当前边界

| 地址 | 用途 |
| --- | --- |
| [状态页](https://guangcheng9.github.io/live-video/) | 查看当轮健康结果与限制 |
| [box.json](https://guangcheng9.github.io/live-video/box.json) | TVBox 的“配置地址”首选单仓；新版本包含通过门禁的原生点播及国内直播 |
| [depot.json](https://guangcheng9.github.io/live-video/depot.json) | 仅供支持 `urls` 多仓格式的客户端使用，包含自有入口及两份完整上游点播配置 |
| [live.m3u](https://guangcheng9.github.io/live-video/live.m3u) | M3U 直播订阅 |
| [live.txt](https://guangcheng9.github.io/live-video/live.txt) | 支持该方言的 TXT 直播订阅 |

本次修复尚未完成公网发布验证，地址保持不变，但公网文件可能仍为首发版本。应先核对状态页版本与实际站点、频道数量。

TVBox 的“配置地址”填写 `box.json`，保存后退出设置重载。如需独立直播，填写本站 `live.txt` 或客户端支持的 `live.m3u`；不要把 `box.json`、`depot.json` 填入直播栏。配置解析失败也可能连带显示“直播源为空”。

此前只有国外直播，是因为没有登记国内来源；此前点播为空，是因为 qist 和高天流云仅作为多仓中的完整上游引用，尚未适配进自有 `sites`。本次增加可独立检测的原生 API。qist 直接配置在当前夜神中连接超时，保留为参考，不再作为已验证可用的接入指引。首页豆瓣推荐不能证明点播已可播放。详见[接入诊断](docs/06-client-compatibility.md)。

当前夜神客户端为 Android 7.1.2、型号 `SM-G955N`、包名 `com.github.tvbox.osc`、版本 `20251016-2311`。原生站点 `filterable: 0` 导致首站未正确初始化，改为 `1` 后已显示分类栏；原生 API 同时过滤父级分类，只展示有实际影片的叶分类，避免点进目录型分类后出现空列表。已短时验证“西游记86版”25 集详情及第 01 集播放；全部频道、其他影片与长期稳定性尚未验收，APK 来源未核实。

本次国内直播终端抽测：赤峰新闻综合已观察到画面及音视频首帧解码；CCTV-1 两次加载约 10 秒后超时并自动切至赤峰，不能记为央视终端播放通过。

首发历史记录：2026-12-08 此夜神版本加载 12 条国外测试频道，Dudelange TV 和 eldo.TV 曾显示节目画面；不能据此确认本次国内频道或点播已通过终端验证。选择多仓上游时仍使用其完整配置，不会自动合并自有直播；其他客户端版本需独立验证。

## 本地开始

需要 Python 3.12+。在项目目录中执行：

```powershell
$env:PYTHONUTF8 = "1"
python -m pip install -e .
python scripts/bootstrap_media_tools.py
python -m livevideo validate-config
python -m livevideo run --mode daily
python -m livevideo verify --dir dist
python -m livevideo serve --dir dist
```

Windows 工具准备脚本校验下载包 SHA-256，仅安装到 `.work/tools/bin`；其他系统可自行安装 FFmpeg/ffprobe 到 PATH。缺少媒体工具会报告 `unsupported/runtime_unsupported`，不能凭入口连通进入直播推荐。

浏览器打开 [本地状态页](http://127.0.0.1:8765/)。订阅为 [点播多仓](http://127.0.0.1:8765/depot.json)、[自有聚合入口](http://127.0.0.1:8765/box.json)、[直播 M3U](http://127.0.0.1:8765/live.m3u) 和 [直播 TXT](http://127.0.0.1:8765/live.txt)。

首次运行只有一轮证据，正式列表可能为空。相同线路与修订的 config、reachability、media、decode 须连续两轮通过，原生点播须完成分类、搜索、详情、播放地址四阶段连续通过。再次运行 daily 可积累下一轮证据，超时、403 或未覆盖项目不会补成通过。`box.json` 只包含达到门禁的站点，存在合格统一站点时才生成 `vod.json`。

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

仓库 [guangcheng9/live-video](https://github.com/guangcheng9/live-video) 已绑定并完成推送。仓库变量 ENABLE_PAGES_PUBLISH=true 已写入并复核，现有定时和手动检测成功后会发布。源码的 publish_pages 输入仍默认为 false，该变量为 true 时不会被手动 false 覆盖。北京时间每两小时 :17 检测，03:43 额外深度抽检；自然定时首次触发仍待观察。检测采用 cloud-public 网络记录，跨运行只上传无 URL 的健康快照与已校验静态站点，不上传来源缓存。

首发历史执行记录：[Validate](https://github.com/guangcheng9/live-video/actions/runs/47995802994)、[云端首轮](https://github.com/guangcheng9/live-video/actions/runs/47996173809)、[云端第二轮](https://github.com/guangcheng9/live-video/actions/runs/47996697116) 均成功。第二轮的静态包通过本地再次校验，保留 2 个版本；4 个配置读取通过，13 条候选中实际导出 11 条直播。该数量是当轮云端结果，不代表家庭网络长期可用。Cloudflare 双站、长期状态分支/CAS、公网自动回滚仍待实现；72 小时观察与实际电视验收仍待完成。该历史轮次尚无统一点播，仅通过多仓保留完整上游配置；本次修复需以新的构建、发布和终端记录验收。

[首次发布](https://github.com/guangcheng9/live-video/actions/runs/47997812362) 的 detect、publish 和公网比对均成功。发布代码为 aea6454490b89854e420a58e7ed164fe6525bccd，版本为 20261208T055432Z-68bcd57a，保留 3 个版本；首发实际导出 12 条直播。状态报告只包含构建时证据，部署结论以独立发布日志和公网比对为准。

2026-12-08 本地云端准备验证：116 项 unittest 全部通过，包含真实本地 FFmpeg 媒体样本、跨运行状态恢复与公网文件比对的 mock 测试；配置校验和两份工作流 YAML 解析通过。实际健康快照导出后，177 个目标/网络摘要与原状态一致。本地结果与真实云端记录分开，均不代表电视已验收。
