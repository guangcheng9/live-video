# 2026-12-09 本地调研与验证

本轮按用户选择，仅做本地验证和调研。扩展代码、来源配置与发布防护未推送或发布。

## 1. 本次结果

北京时间 15:15—15:23 完成两轮真实 API/媒体探测，第二轮版本为 `20261209T071908Z-798ca1de`。输入直播清单由本地 checkout 注入，媒体请求通过生产 Fetcher 执行；没有远程重抓 raw main 清单。

| 项目 | 本次结果 |
| --- | --- |
| 候选库存 | 48 个频道条目、59 条直播线路、5 个原生点播站 |
| 双轮合格直播 | 38 个频道条目、45 条线路，覆盖 34 个不同频道名称 |
| 双轮合格点播 | 非凡、最大；config/catalog/search/detail/resolve/media/decode 各连续两轮通过 |
| 本地导出 | 45 条 M3U 线路、2 个统一点播站、1 个多仓条目 |
| 产物校验 | 18 个产物文件通过，`last_published_at=null` |
| 自动化测试 | 本轮 154 项通过；配置校验通过 |

早上本地版本 `20261209T013107Z-488e1548` 的 45 个频道条目、52 条线路和 5 个点播站属于另一时段的历史结果，本轮没有沿用这些通过状态。数量下降体现具体接口和网络表现的波动。

## 2. 失败与未覆盖

| 点播站 | 本次证据 |
| --- | --- |
| 非凡、最大 | 各自固定样本七阶段连续两轮通过 |
| 百度 | 第一轮配置超时；第二轮搜索超时，其他被执行阶段成功 |
| 魔都 | 两轮配置读取超时，未进入本次构建 |
| U酷 | 第一轮分类超时；第二轮完整成功，功能阶段仅积累一轮成功 |
| qist、高天流云完整引用 | 两轮配置读取超时；不计入统一点播数量 |

59 条直播中 14 条未达双轮线路门禁；其中部分频道仍有合格备线，故不等于 14 个频道全部失败。没有合格线路的 10 个频道条目为内蒙古卫视 SD、天津卫视 HD、河南卫视 SD、湖南卫视 HD、甘肃卫视 SD，以及 CCTV-7/9/10/12/15 HD。

第二轮非通过观察共 13 条：配置超时 3 条、百度搜索超时 1 条、直播连通性白名单拒绝 1 条、直播媒体白名单拒绝 3 条、直播媒体超时 2 条、直播连接失败 1 条、直播解码失败 2 条。CCTV-10、湖南、辽宁、CCTV-15 的相应线路发生 `host_not_allowed`；记录未保存具体被拒主机和重定向链，不能断言已定位动态目标。

第二轮 57 条通过的媒体观察都记录 `liveness=not_checked`，另外 6 条失败或受限的媒体观察未提供此字段。`media_checked=60` 和 `media_pass=57` 包含点播样本，不能当作直播通过数。短解码目标仅 1 秒；本次没有新增长播、媒体序号推进、电视端或 72 小时验证。当前结论限于本地有限样本门禁。

## 3. 来源追溯

历史保存快照中，59/59 直播 URL 找到精确匹配：best-fan 中出现 47 条、Guovin 保存输出 21 条、iptv-org 16 条，三组有重叠。原始下载时间及部分文件路径、发现时 commit 尚未恢复。

本轮通过公开 GitHub Contents API 取得固定 commit 文件后，37/59 直播地址和 5/5 点播端点仍有匹配。其余 22 条只表示当前所取文件未收录，不能据此判定媒体失效。当前固定 commit 表示重新核对时的存在证据，不冒充原始发现 revision。

| 上游 | 本次固定 commit | 文件 |
| --- | --- | --- |
| iptv-org/iptv | `5cdd13c1378055e670173ec51acca51fba784685` | streams/cn.m3u |
| best-fan/iptv-sources | `8f6f2357f7cf7aa7a32b3c77cb6a9c0d4f872a59` | cn_all.m3u8、cn_all_status.m3u8 |
| Guovin/iptv-api | `6ea026fd8522e3755f7197a77e21218c2f6a7514` | README.md；当前树未找到对应输出清单 |
| qist/tvbox | `93d6e60ea322b30e7bcc357130529ef65fad1cf2` | jsm.json |
| puppet680/KVideo-config | `0bd832570f8712ae2a1edfeac13e815540bf5ae0` | lite.json、KVideo-config.json |

逐条文件路径、行号、SHA-256 和固定链接见[来源台账](evidence/2026-12-09/source-provenance.json)与[地址说明](07-source-provenance.md)。历史快照中百度 API 为删除 `?ac=list` 后的规范化匹配；当前 KVideo 文件另有精确端点记录。

## 4. GitHub 项目选择

下表来自北京时间 2026-12-09 15:16 的公开 API 快照，是累计 stars，不是当日 Trending 排名。最近 push 日期按 UTC 展示。

| 项目 | Stars | 最近 push | 本项目的研究用途 |
| --- | ---: | --- | --- |
| iptv-org/iptv | 146,237 | 2026-12-09 | 直播候选及频道组织方式 |
| Guovin/iptv-api | 26,525 | 2026-10-14 | 采集、测速、输出工具 |
| j4Uq/TVBoxOSC | 18,646 | 2026-11-12 | 客户端构建与发行研究 |
| qist/tvbox | 13,753 | 2026-12-09 | 配置和端点发现，逐站适配 |
| FongMi/TV | 11,032 | 2026-12-06 | 客户端及配置行为 |
| gaotianliuyun/gao | 8,371 | 2024-11-17 | 历史配置结构参考 |
| takagen99/Box | 3,140 | 2026-02-27 | 实验性客户端参考 |
| best-fan/iptv-sources | 1,140 | 2026-12-08 | 国内直播候选发现 |
| FongMi/CatVodSpider | 967 | 2026-12-02 | Java、Python、QuickJS 适配开发 |

Guovin 当前 README 明确旧 raw `output` 地址不再更新，项目要求自行添加数据源，定时运行应研究 Docker、CLI 或 GUI。qist 更新活跃，但作者没有承诺配置有效性和时效性。gao 当天的 `updated_at` 不代表当天推送；最近 push 仍在 2024 年。客户端、配置合集、采集工具分别评估，不能统一当作可播放订阅。

项目 API 地址与 README blob SHA 见[元数据快照](evidence/2026-12-09/github-projects.json)。项目热度和代码许可不能证明第三方媒体稳定性、运营方或转播许可。

## 5. 公网快照与本地证据

本轮北京时间 15:12:14—16 只读取得 `current.json`、`box.json` 和 `health.json`，对应公网版本 `20261209T044902Z-977d2309`，生成于北京时间 12:49:36。box 有百度、非凡两个站及一个直播组，health 报告导出 14 条 M3U 线路；此次未逐文件字节比对实际 M3U，也未终端实播。该结果由原有云端任务产生，本次没有发布扩展。旧空版本 `20261208T182940Z-524db0eb` 是历史故障。

[验证摘要](evidence/2026-12-09/validation-summary.json) 保存两轮统计、失败阶段、配置哈希和本地校验；[公网只读摘要](evidence/2026-12-09/public-snapshot.json) 保留抓取文件哈希与报告数量。原始快照和媒体样本保存在被忽略的 `.work/` 中，不随文档复制。候选中的 `code_revision` 为 null，摘要另记审计时 Git HEAD，不能替代采集器写入的 revision。

已有本地文件可按下列命令检查；重新探测会产生新的时点结果，应使用新的输出目录：

```powershell
python run.py validate-config
python run.py verify --dir .work/continuation-20261209-validation/site
python .work/continuation-20261209/summarize_validation.py
python .work/continuation-20261209/match_provenance.py
```

若继续真实播放验证，应先选已合格的本地样本，在夜神逐站/逐频道记录实际首帧与播放时长；白名单拒绝则先记录完整目标链再评估具体主机，保留现有来源级约束。家庭网络、长播和云端双轮仍需单独取得证据。
