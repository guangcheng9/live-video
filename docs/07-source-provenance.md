# 来源地址与采集溯源台账

更新：2026-12-09。播放器配置入口、采集清单、点播 API、媒体线路和发现仓库分别记录。`origin_repository` 是发现出处；`media_allowed_hosts/ports` 是探测访问边界，不能表示媒体运营方。

本轮完成 59 条直播 URL 的逐条历史快照比对，并为当前仍能找到的 37 条直播和全部 5 个点播端点固定上游 commit。原始发现时的 commit 和获取时间仍未恢复；本轮固定的 commit 只表示当前文件存在性。完整结果见[本轮调研与验证报告](08-research-validation-20261209.md)及[机器台账](evidence/2026-12-09/source-provenance.json)。

## 1. 播放器入口与公网快照

| 用途 | 地址 | 已取得的证据 |
| --- | --- | --- |
| 主配置 | `https://guangcheng9.github.io/live-video/box.json` | 北京时间 2026-12-09 15:12:14—16 只读抓取：版本 `20261209T044902Z-977d2309`，2 个点播站、1 个直播组；同次 health 报告 14 条 M3U 线路 |
| 直播 M3U | `https://guangcheng9.github.io/live-video/live.m3u` | 数量来自同次 health；本次未逐文件比对实际 M3U，不将 health 数量写成完整公网验收 |
| 直播 TXT | `https://guangcheng9.github.io/live-video/live.txt` | 输出入口；不同客户端方言仍需实测 |
| 本地本轮构建 | `.work/continuation-20261209-validation/site/` | `20261209T071908Z-798ca1de`，38 个频道条目、45 条直播线路、2 个点播站；18 个版本文件通过产物校验 |

旧 `20261208T182940Z-524db0eb` 发布空配置是历史故障。本次扩展和空服务发布保护仍未推送或上线；用户本轮选择仅做本地验证和调研。公网快照由原有任务产生。

`box.json` 的直播引用带 release ID。客户端应重新加载主配置并核对 `current.json`，避免沿用缓存中的旧 release。本地构建 base URL 是 `http://127.0.0.1:18766/`，仅适用于开发电脑及已有临时反向转发的模拟器；本轮未启动服务，实体电视不能使用电脑回环地址。

## 2. 五个原生点播 API

这些是 `type: 1` JSON API；客户端通过分类、搜索、详情取得播放地址，实际媒体通常来自其他 CDN。

| ID | API 地址 | 当前固定文件中的位置 | 15:15—15:23 本地双轮结果 |
| --- | --- | --- | --- |
| `native_ffzy` | `http://ffzy.tv/api.php/provide/vod/` | qist `jsm.json:136` | 七阶段连续两轮通过，可进入本次构建 |
| `native_bdzy` | `https://api.apibdzy.com/api.php/provide/vod` | qist `jsm.json:146` 是附 `?ac=list` 的规范化匹配；KVideo `KVideo-config.json:187` 精确匹配 | 第一轮配置超时，第二轮搜索超时，未达门禁 |
| `native_modu` | `https://www.mdzyapi.com/api.php/provide/vod` | KVideo `lite.json:125`、`KVideo-config.json:75` | 两轮配置超时，未进入本次构建 |
| `native_uku` | `https://api.ukuapi88.com/api.php/provide/vod` | KVideo `lite.json:77`、`KVideo-config.json:145` | 第一轮分类超时，第二轮完整通过；功能阶段仅一轮成功，未达门禁 |
| `native_zuida` | `https://api.zuidapi.com/api.php/provide/vod` | KVideo `lite.json:133`、`KVideo-config.json:96` | 七阶段连续两轮通过，可进入本次构建 |

固定文件为 [qist/tvbox 的 jsm.json](https://github.com/qist/tvbox/blob/93d6e60ea322b30e7bcc357130529ef65fad1cf2/jsm.json)、[KVideo 的 lite.json](https://github.com/puppet680/KVideo-config/blob/0bd832570f8712ae2a1edfeac13e815540bf5ae0/lite.json) 和 [KVideo-config.json](https://github.com/puppet680/KVideo-config/blob/0bd832570f8712ae2a1edfeac13e815540bf5ae0/KVideo-config.json)。文件 SHA-256、blob SHA、获取时间及各 URL 行号保存在机器台账。

早上的保存证据实际为 qist `jsm.json` 和 KVideo `lite.json`；此前可变分支 `KVideo-config.json` 的旧行号不再作为本次逐条证据。历史保存快照有 4/5 API 精确匹配，百度需删除 `?ac=list`；本次当前固定文件中百度另有精确记录，因此 5/5 端点都有当前记录。

七阶段为 config、catalog、search、detail、resolve、media、decode。每站只抽登记样本，短解码目标 1 秒。早上五站通过的记录和本次两站通过分别保留。历史夜神实播为非凡单集、魔都单集；本次未新增终端实播。`redistribution: own` 指自编适配配置，不表示拥有 API 或节目版权。

完整引用 `qist_reference` 和 `gao_reference` 独立列为参考，不计入统一点播数量；本轮两者配置读取均超时。研究通过 GitHub Contents API 取得文件，不等于 TVBox 或生产采集器能读取其 raw 入口。

## 3. 国内直播逐条出处

登记采集地址为 `https://raw.githubusercontent.com/guangcheng9/live-video/main/config/live-domestic.m3u`，本地文件是 [`config/live-domestic.m3u`](../config/live-domestic.m3u)，包含 41 个不同内容频道、48 个区分 HD/SD 的频道条目、59 条候选线路。

| 证据层次 | 匹配结果 | 限制 |
| --- | --- | --- |
| 历史保存文件逐 URL 比对 | 59/59 精确匹配；best-fan 出现 47 条、Guovin 保存输出 21 条、iptv-org 16 条，存在重叠 | 文件哈希和行号已记录；原始获取时间、commit 部分未知 |
| 当前固定 commit 文件 | 37/59 精确匹配 | 其余 22 条仅表示当前所取文件未收录，不表示一定失效 |
| 本次本地双轮媒体门禁 | 45/59 线路、38/48 频道条目合格，覆盖 34 个不同频道名称 | 使用本地 M3U 注入；API/媒体请求真实，未重新读取 raw main 清单 |

当前固定直播文件是 [iptv-org 的 streams/cn.m3u](https://github.com/iptv-org/iptv/blob/5cdd13c1378055e670173ec51acca51fba784685/streams/cn.m3u)、[best-fan 的 cn_all.m3u8](https://github.com/best-fan/iptv-sources/blob/8f6f2357f7cf7aa7a32b3c77cb6a9c0d4f872a59/cn_all.m3u8) 和 [cn_all_status.m3u8](https://github.com/best-fan/iptv-sources/blob/8f6f2357f7cf7aa7a32b3c77cb6a9c0d4f872a59/cn_all_status.m3u8)。iptv-org 本次文件与保存快照字节相同；这是相同内容的当前存在证据，不能推断早先实际获取时间。

[Guovin 当前 README](https://github.com/Guovin/iptv-api/blob/6ea026fd8522e3755f7197a77e21218c2f6a7514/README.md) 已说明旧 raw output 地址不再更新，工具本身要求用户添加数据源。当前仓库树没有可对应的 M3U 输出，因此历史 `guovin-ipv4.txt` 只作为保存快照，不补写当前播放清单 commit。

45 条合格线路比早上 52 条少，原因包括超时、连接失败、短解码失败、主机白名单拒绝和仅积累一轮成功。湖南、CCTV-15、辽宁的媒体请求及 CCTV-10 的连通请求发生 `host_not_allowed`；观察未保存被拒目标和重定向链，不能据此断言具体节点。保持来源级访问边界，不靠放宽白名单增加数量。

第二轮 57 条通过的媒体观察均记录 `liveness=not_checked`；另外 6 条失败或受限的媒体观察没有该字段。历史独立复查曾记录台标和媒体序号推进；本次双轮没有新增长播、序号推进或电视端验证。媒体运营方及逐条转播许可仍未确认。

## 4. 热度与维护状态

北京时间 2026-12-09 15:16 公开 GitHub API 快照保存于[项目元数据](evidence/2026-12-09/github-projects.json)。`pushed_at` 表示最近推送，`updated_at` 不代替代码维护时间。

| 项目 | Stars | 用途与接入判断 |
| --- | ---: | --- |
| [iptv-org/iptv](https://github.com/iptv-org/iptv) | 146,237 | 直播发现清单，按具体 URL 抽检 |
| [Guovin/iptv-api](https://github.com/Guovin/iptv-api) | 26,525 | 采集/测速/生成工具，研究 Docker、CLI、GUI；不沿用旧 raw output |
| [qist/tvbox](https://github.com/qist/tvbox) | 13,753 | 活跃配置合集，作为候选发现和适配参考 |
| [FongMi/TV](https://github.com/FongMi/TV) | 11,032 | 客户端与配置行为参考 |
| [gaotianliuyun/gao](https://github.com/gaotianliuyun/gao) | 8,371 | 最近 push 为 2024-11-17，保留历史结构参考 |
| [best-fan/iptv-sources](https://github.com/best-fan/iptv-sources) | 1,140 | 国内候选清单，项目自述检测与本地结果分开 |
| [FongMi/CatVodSpider](https://github.com/FongMi/CatVodSpider) | 967 | Java、Python、QuickJS 适配开发范例 |

Stars 是累计关注度，本表不是 GitHub 当日 Trending 榜单，也不表示具体线路稳定。仓库许可证与第三方媒体许可分别核验。

## 5. 留存与复现

[机器台账](evidence/2026-12-09/source-provenance.json) 保存配置行号、URL 哈希、历史文件/行号/哈希、当前固定文件 commit 和行号；历史匹配、当前匹配分别保留。原始快照与脚本位于本地忽略目录 `.work/continuation-20261209/`。

[验证摘要](evidence/2026-12-09/validation-summary.json) 保存两轮 ID、配置文件哈希、逐项失败、合格计数和产物校验。候选的 `code_revision` 仍为 null；摘要另记审计时 checkout 的 Git HEAD，不能替代采集器当时写入的 revision。复现命令与后续针对性验证见[本轮报告](08-research-validation-20261209.md)。
