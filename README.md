# live-video · 源聚合与监测

登记少量点播与直播来源，聚合检测，生成自己的订阅和健康报告。

当前已完成本地 Python 流水线，登记了 2 个点播配置与 2 个直播列表。点播保留完整上游引用；直播经分阶段检测后输出 M3U/TXT。已补齐 GitHub Actions 检测、跨次健康快照恢复和可选 GitHub Pages 发布配置，尚未在真实仓库运行或部署公网。用户选择先做云端，电视客户端和长期稳定性后续验收。日期：2026-12-08。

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

首次运行只有一轮证据，直播列表为空属于正常门禁结果。相同线路和修订的 config、reachability、media、decode 均连续两轮通过后才可进入推荐；再次执行 daily 可积累下一轮证据。超时或未覆盖线路不会被补成通过。统一点播尚未适配，当前 `box.json` 的 sites 为空，不生成 `vod.json`；点播使用多仓中的两份完整上游配置。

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

## 接下来

已绑定 GitHub 仓库 guangcheng9/live-video；提交推送后，手动运行 Cloud monitor 检查云端检测结果，再启用 GitHub Pages 取得公网订阅。默认只检测，publish_pages 默认为 false；持续发布需显式设置 ENABLE_PAGES_PUBLISH=true。检测采用 cloud-public 网络记录，跨运行只上传无 URL 的健康快照与已校验静态站点，不上传来源缓存。

当前目录已初始化 main 分支并绑定 origin=https://github.com/guangcheng9/live-video.git，真实调度和公网地址待仓库首跑验证。Cloudflare 双站、长期状态分支/CAS、公网自动回滚仍待实现；72 小时观察与实际电视验收仍待完成。新增客户端 profile 不代表已支持其具体版本，当前统一点播 sites 仍为空，点播通过多仓保留完整上游配置。

2026-12-08 云端准备验证：116 项 unittest 全部通过，包含真实本地 FFmpeg 媒体样本、跨运行状态恢复与公网文件比对的 mock 测试；配置校验和两份工作流 YAML 解析通过。实际健康快照导出后，177 个目标/网络摘要与原状态一致。上述结果不代表 GitHub Actions、真实公网部署或电视已验收。
