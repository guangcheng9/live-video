# 两类来源与准入

2026-12-10，当前项目来源统一为两类：

| 类别 | 获取方式 | 纳入要求 |
| --- | --- | --- |
| 聚合站 `aggregator` | 从 `https://0.12yue.de5.net/` 的目录、镜像、自定义配置读取并展开 | 完整读取、JSON/JSONC 或 M3U/TXT 解析成功、结构有效，保存原依赖地址和快照哈希 |
| 自动获取 `automatic` | 此前助手发现的公开配置、点播 API 和直播线路 | 逐站/逐线路完成当前访问、功能、媒体识别和 FFmpeg 短时解码；缺证据、失败、超时或过期均不纳入可用订阅 |

同一资源在两类中出现时取聚合站，保留全部发现渠道和检测证据，不再生成“双方来源”第三类。HTTP/HTTPS、有效查询参数、不同插件规则依赖分别保留，不能仅凭名称合并。点播端点去掉末尾斜杠、默认端口及 MacCMS 的 `ac=list`；直播播放参数及请求头保留。

`config/source-catalog-inputs.json` 保存可复现的发现入口和原直播候选。`scripts/refresh_source_catalog.py` 每次重新读取聚合站的 `config.json`、`list.txt`、`livelist.txt` 和自定义配置，逐份解析、展开内部站点及直播地址，再按规则去重和检测剩余自动获取源。仅解析聚合配置，不执行第三方插件。

自动点播要求 config/catalog/search/detail/resolve/media/decode 全通过；自动直播要求 config/reachability/media/decode 全通过。媒体只读取受限大小的样本，在本地执行约 1 秒解码，证据有效期为 24 小时。完整远程清单读取通过不能替代其中每条线路的播放检测。

生产注册 `config/sources.yaml` 使用 `source_category`、`source_origin`。已登记的 5 个原生 API 同时出现在聚合配置中，归入聚合站；它们进入原生产 `box.json` 时仍须通过现有双轮媒体门禁。未经播放验证的自动完整配置保留诊断，不进入生产多仓。

## 本轮结果

2026-12-10 本地 `local-public` 真实网络检测及快照复查：目录共展开 162 个配置地址（48 份备份、110 份直播清单、4 个自定义配置）。镜像和内容重复配置归并；合格导出包含 50 个去重后的点播配置、81 份去重后的直播清单。另有 9 份直播清单没有有效公网 HTTP 线路、编码错误或读取失败，均未纳入。内部站点的数量是配置记录数量，不表示已逐站播放。

聚合配置与此前自动获取的 59 条直播逐地址交叉比对；重复项归聚合站。剩余自动获取台账 53 项，本轮合格 32 项：1 个点播 API（360 资源）和 31 条直播线路。其余 21 项保留缺失阶段或失败原因，不进入自动可用订阅。上述数量对应本轮样本，未进行电视端及长时间播放。

机器结果在 `.work/source-catalog-20261210/source-catalog.json`；报告与订阅在 `.work/source-review-20261209/final-report/`。报告目录沿用此前地址，内容已更新为本轮两类来源。新报告和订阅仍是本地生成结果。

`dist/` 是此前生产流水线生成的本地构建，本轮没有覆盖。当前两类来源必须使用下列命令服务 `final-report/` 目录；`python -m livevideo serve --dir dist` 仍显示此前构建。新报告中的聚合目录配置没有自动并入生产 `dist/` 或公网订阅。

可提交的检测摘要在[两类来源验证证据](evidence/2026-12-10/source-category-validation.json)，记录分类数量、实际导出条目和未纳入原因。

## 复现

```powershell
python scripts/refresh_source_catalog.py
# 仅复查现有完整快照，并重试解析失败的聚合配置，不重置播放证据时间：
python scripts/refresh_source_catalog.py --retry-failed --budget-seconds 300
python scripts/build_source_review.py --base-url http://127.0.0.1:18766/
python -m http.server 18766 --bind 127.0.0.1 --directory .work/source-review-20261209/final-report
```

| 文件 | 用途 |
| --- | --- |
| `index.html` | 来源分类、准入筛选及失败原因 |
| `source-catalog.json` | 全部候选与本轮检测证据 |
| `aggregator-sources.json` | 已解析的聚合站台账，包括内部站点 |
| `aggregator-depot.json` | 聚合站多仓入口 |
| `aggregator-live.json` | 已解析聚合站直播清单入口 |
| `automatic-sources.json` | 当前播放验证通过的自动获取台账 |
| `automatic-box.json` | 自动获取单仓配置 |
| `automatic-vod.json` / `automatic-live.m3u` | 自动获取的合格点播 / 直播 |
| `depot.json` | 包含聚合配置和自动获取入口的多仓 |

构建报告时重新检查自动证据有效期、聚合快照 SHA-256 及正文可解析性。需要电视访问时将 `--base-url` 改成电脑的局域网地址并调整服务监听地址。
