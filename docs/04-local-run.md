# 本地运行说明

日期：2026-12-09；环境：Windows、Python 3.12、Asia/Shanghai。当前可在本地完成来源登记、直播/点播检测、聚合构建和健康报告。Actions 检测及 Pages 首次发布已有历史运行；本次扩展的新云端两轮与新公网文件仍待验收，详见[云端部署说明](05-cloud-deployment.md)。

## 当前功能

| 能力 | 当前行为 |
| --- | --- |
| 来源登记 | 读取 config/sources.yaml，检查字段、精确域名、启停、优先级和网络范围 |
| 点播 | 五个 `type: 1` 原生 JSON API 站点执行配置、分类、搜索、详情、解析、媒体读取和短解码；qist/gao 完整配置仅作诊断，不进入当前生产多仓 |
| 直播 | 解析 M3U/TXT、频道映射、完整地址与请求头去重、来源追溯、多线路排序 |
| 检测 | config、reachability、media、decode 分阶段；媒体工具只读取受控下载后重建的本地样本 |
| 健康 | 按目标、修订、网络和阶段保存证据；三次连续失败隔离，两次连续通过恢复，过期单独展示 |
| 产物 | 本地生成版本目录、manifest、根入口、直播订阅、health.json 和 index.html；验证哈希及引用 |
| 本地预览 | serve 提供只读 HTTP 文件服务；默认只监听本机 |

生产点播适配器不执行 JAR/JS/Python，也不镜像完整来源配置或插件。五个已登记原生 API 均须按同修订、同网络完成 config、catalog、search、detail、resolve、media、decode，并在两个独立轮次通过，才能进入自有 `box.json` / `vod.json`。历史本地双轮抽样见本节末的记录；每站仅抽取固定媒体样本，不代表全片库可播。snapshot/adapted 完整 VOD 仍被生产流水线阻止发布。

2026-12-10 两类来源报告另在 `.work/source-review-20261209/final-report/`，聚合目录的已解析快照和自动获取合格订阅由该报告提供；复现与服务命令见[两类来源与准入](10-source-categories.md)。本次未覆盖 `dist/`；下文 `serve --dir dist` 用于生产构建目录，不能用它查看新报告。

直播推荐固定要求当前有效来源及线路的 config、reachability、media、decode 均有新鲜且连续两轮通过的证据。缺工具、预算跳过和证据不足不会降低门禁。首次运行尚无两轮证据，生成空直播属于正常结果；已有历史状态时会按相应证据判断。

## 安装与首次运行

在项目目录打开 PowerShell，执行。PYTHONUTF8 设置仅影响当前终端的 Python 输出，用于避免中文诊断乱码：

```powershell
$env:PYTHONUTF8 = "1"
python --version
python -m pip install -e .
python scripts/bootstrap_media_tools.py
python -m livevideo validate-config
python -m livevideo run --mode daily
python -m livevideo verify --dir dist
```

Python 需为 3.12 或更新版本。项目 Python 依赖为 PyYAML；`pip install -e .` 安装项目及声明依赖。Windows 工具脚本从所选发行版下载包与 SHA-256，验证后仅提取 ffmpeg.exe、ffprobe.exe 到 `.work/tools/bin/`，并保存 `receipt.json`；不修改系统 PATH。其他系统可自行将这两个工具安装到 PATH。工具不存在或不能启动时报告 `unsupported/runtime_unsupported`。

首次 daily 结束后可再次运行，积累独立轮次：

```powershell
python -m livevideo run --mode daily
python -m livevideo verify --dir dist
python -m livevideo serve --dir dist
```

打开 [本地状态页](http://127.0.0.1:8765/)。服务以前台进程运行，按 Ctrl+C 停止。停止服务不会删除生成文件。联网失败、超时和未适用线路会保留真实状态；两次执行不保证全部线路都能进入推荐。

当前配置的 light 每轮最多抽查 80 条媒体，daily 最多 100 条；整个运行的请求时间预算分别为 600 和 1200 秒，超出预算的线路标为 skipped，不会补成通过。light 与 daily 是本地运行模式；云端另由 Actions 调度，定时能力与本地命令分开。

## 分开执行与目录

```powershell
python -m livevideo collect --mode light --state .work/state --out .work/candidate
python -m livevideo collect --mode daily --state .work/state --out .work/candidate
python -m livevideo build --input .work/candidate --base-url http://127.0.0.1:8765/ --out dist
python -m livevideo verify --dir dist
```

`run` 合并 collect、build 和构建后的校验；`collect` 只更新本地状态和候选；`build` 可对最近候选重建并在发布时重新检查有效期。`--network` 选择已登记的网络 profile，名称本身不能证明已经完成家庭或云端探针验收。

| 位置 | 用途 |
| --- | --- |
| config/sources.yaml | 人工来源登记，新增媒体域名先审阅再加入 |
| config/policy.yaml | 小规模运行预算和策略覆盖；未填写项合并 registry 默认值 |
| config/channels.yaml | 人工频道别名映射 |
| config/clients.yaml | 客户端候选能力；实际版本与设备目前未验收 |
| .work/state/snapshot.json | 本地健康计数、修订与阶段证据 |
| .work/state/sources.json | 来源缓存及最近成功内容，私有诊断数据 |
| .work/state/latest-run.json | 最近一次采集摘要与诊断，构建失败时先查看这里 |
| .work/candidate/candidate.json | 最近候选，含标准模型和检测明细，不作为公开报告 |
| .work/media/ | 每次媒体抽样的临时目录，检测结束清理 |
| dist/ | 生产流水线构建目录；当前保留此前构建，本次两类来源报告未覆盖它 |
| .work/source-review-20261209/final-report/ | 本轮两类来源的本地报告、聚合目录快照及合格自动获取订阅 |

不要将整个 `.work/` 当作网站发布。`collect.lock` 防止本地同时采集；如异常退出留下锁，应先确认对应进程已经结束，再移除残留锁。不要通过删除健康状态来“修复”失败，这会丢失连续计数，重新回到首次观察。

## 订阅怎么使用

| 文件 | 用途与当前边界 |
| --- | --- |
| depot.json | 生产点播多仓入口；首项为自有 box；现有 qist/gao 仅诊断，不进入当前构建 |
| box.json | 自有聚合入口；本地 staging 的双轮门禁已导出5个原生点播站和合格国内直播，公网尚未更新 |
| live.m3u | 已达门禁的多线路直播 |
| live-primary.m3u | 每频道第一条合格线路，方便通用播放器 |
| live.txt | 能表达必要字段的 TXT 版本；不能表达头部的线路不会被静默简化 |
| health.json / index.html | 公开报告和状态页，包含网络、阶段、检测时间、过期与未覆盖情况 |
| current.json | 供程序和运维读取的当前版本指针 |
| releases/RELEASE_ID/ | 不可变的版本内容及 manifest |

同机访问生产构建时，例如 [点播多仓](http://127.0.0.1:8765/depot.json) 或 [直播 M3U](http://127.0.0.1:8765/live.m3u)。电视客户端是否支持多仓、lives 格式、请求头或 TXT 多线路，需要使用具体客户端版本实测；当前没有已验收设备。选择新报告中的聚合配置时，客户端使用该配置自身的上下文和直播设置；qist/gao 不作为当前生产多仓入口。

局域网电视不能用电脑的 127.0.0.1。将下例地址替换为电脑的真实局域网地址，并确保电视可访问该端口：

```powershell
python -m livevideo run --mode daily --base-url http://192.168.1.10:8765/ --out dist-lan
python -m livevideo verify --dir dist-lan
python -m livevideo serve --dir dist-lan --bind 0.0.0.0 --port 8765
```

也可对已有候选使用 `build --input .work/candidate --base-url http://192.168.1.10:8765/ --out dist-lan`，避免再次采集。改变 base URL 会改变文件内容；同一个输出目录中已经存在的 release ID 不可覆盖。更换地址时使用新输出目录，或重新 run 产生新版本。仅修改 serve 的 bind 不会改写订阅里的绝对引用。

## 结果与故障判断

| 结果 | 含义与处理 |
| --- | --- |
| pass | 该网络、修订、阶段与时间的样本通过；不是所有内容长期可用 |
| fail | 本次适用检测明确失败，查看 error_code；连续失败按阶段累计 |
| inconclusive | 截断、限流、预算内证据不足等，不能补成通过或直接累计坏源 |
| skipped | 本轮未覆盖，例如媒体抽样预算耗尽；保留原证据及其真实有效期 |
| unsupported | 当前环境、主机/协议策略或工具不支持，先核对能力和登记 |

HTTP 200 返回 HTML 仍会失败。HLS 清单与首分片可读、ffprobe 识别轨道、ffmpeg 短时解码分别构成不同证据；当前流水线直播检测 `liveness=not_checked`。2026-12-09 另有独立短时播放列表序号复查，但没有全程播放、卡顿、跨网络或本轮电视实播结论。

退出码 `0` 表示命令流程完成，局部来源失败仍写入报告；`2` 是配置/契约错误；`3` 为发布门禁拒绝；`4` 为运行环境错误或中止。检测或构建失败时保留已有本地产物，先查命令输出、latest-run.json 和候选。当前不支持失败后独立更新公网 health.json，旧站点报告仍对应最近成功构建及其原始时间。

## 实际验证记录

先记录 2026-12-09 本地扩展 staging，再保留 2026-12-08 的历史本机 `local-public` 测试。两者均不能外推为云端网络或电视网络的完整可用性。

| 记录 | 实际结果 |
| --- | --- |
| 扩展双轮第一轮 `20261209T012746Z-0fbab61d` | `local-public`、`local-expansion-staging`；国内 M3U 输入来自本地 checkout 字节，API/媒体实际联网；采集状态作为下一轮的 base state |
| 扩展双轮第二轮 `20261209T013107Z-488e1548` | 同一 staging 配置；45个频道条目、52条线路有本轮合格证据；5个原生点播站的 config/catalog/search/detail/resolve/media/decode 均连续通过两轮 |
| 扩展构建 | `valid=true`，18个文件、保留1个版本；生成时间 `2026-12-09T01:34:31Z`，`last_published_at=null`，base URL `http://127.0.0.1:18766/`；只在本机可读，不是云端或公网发布 |
| 点播终端抽测 | 夜神 TVBox `20251016-2311` 中，魔都《西游记续集》第01集曾观察到实际视频画面；只覆盖该站、该集和该模拟器样本，其余四站没有同等终端验收 |
| 直播终端抽测 | 本轮暂未完成频道选择与换台验收。此前国内临时清单曾观察到个别频道画面；不能据此声称当前45个合格条目均已终端播放 |

初始来源为 qist/tvbox 的 jsm.json、gaotianliuyun/gao 的 0825.json，以及 iptv-org/iptv 的 streams/ad.m3u 和 streams/lu.m3u。两份点播原配置分别有 161、135 个站点；报告每来源最多保留 80 个结构样本，共 160 个，不截断客户端读取的原始 reference 配置。直播共规范化 13 条线路：Andorra 1 条、Luxembourg 12 条，其中一条公开 IP 使用 5001 端口，不符合当前公共探针端口策略。

| 记录 | 实际结果 |
| --- | --- |
| 真实第一轮 20261208T040317Z-c23e25db | 4 个来源配置通过；13 条直播线路；抽中 12 条媒体，11 条媒体识别及短解码通过，1 条超时；另一条受端口策略限制 |
| 真实第二轮 20261208T041619Z-84ae9f87 | 完成于 2026-12-08T04:17:03Z，即北京时间 12:17:03；4 个登记来源中 3 个新鲜配置通过，gao_reference 拉取超时 |
| 第二轮直播抽检 | 13 条线路中选取 12 条：1 条因 network_unsupported 未执行，实际执行 11 条，10 条媒体识别及短解码通过，1 条 HTTP 错误；另 1 条本轮 skipped_budget |
| 正式本地产物 | 10 条合格直播线路；depot 共 3 个入口，为自有 box 和 2 份完整上游 reference；统一 sites 为 0，不生成 vod.json |
| 本地真实 HLS 集成 | FFmpeg 生成音视频 HLS，经本地 HTTP、受控下载、ffprobe 与 ffmpeg 短解码通过；探针回归 12 项通过 |
| 全量回归 | `python -m unittest discover -s tests -v`：95/95 通过，0 跳过，用时 17.083 秒 |
| 磁盘产物校验 | `verify_release` 返回 valid=true，files=24，retained_releases=2 |
| 独立本地 HTTP 校验 | 临时本地 HTTP 服务读取 16 个根入口及当前版本文件，全部 HTTP 200，响应字节与磁盘一致；此项未涉及公网或电视客户端 |

gao_reference 第二轮的失败码为 `fetch_timeout`。已有 reference 外链按 6 小时窗口保留至 `2026-12-08T10:03:18Z`，即北京时间 18:03:18；记录 `using_snapshot=false`、`externally_mutable=true`，不宣称已恢复自有点播快照或上游内容可用。保留窗口到期后，下次构建按规则移除；任务停止时静态文件不会自行消失，状态页仍按时间提示过期。

第一轮没有满足连续两轮直播准入；第二轮已有 10 条线路满足当前门禁。推荐条目随后续独立轮次、修订和有效期变化，两轮有限样本不代表已完成 72 小时观察、清单推进、全程播放、电视实播或公网部署验收。

本轮校验元数据保存在本机 `.work/verification/20261208T041619Z-84ae9f87.json`，包含 HTTP 读取路径、字节数与哈希；它属于私有工作记录，不在静态站点发布。两轮各自的公开 health.json 随版本保存在 `dist/releases/` 对应目录。

## 2026-12-09 下午复测

本轮仅继续本地验证和调研，未推送或发布。15:23完成的双轮版本 `20261209T071908Z-798ca1de` 导出38个频道条目、45条线路和非凡/最大2站；早上52条线路、5站的结果另存为历史证据。本次使用本地M3U注入、真实API/媒体请求，18个产物文件校验通过；154项测试通过。详细失败、固定commit来源证据与复现命令见[本轮报告](08-research-validation-20261209.md)。

## 后续交付

1. 运行新版 GitHub Actions 双轮采集，核对非空门禁与扩展后的公网关键文件，再从目标 TVBox 地址加载发布版。
2. 完成国内直播换台及其余原生点播站终端样本验收；记录失败、超时和未覆盖项。
3. 对通过样本持续观察 72 小时；长期结果与配置/媒体抽检分别展示。
4. 按需实现长期状态分支/CAS、Cloudflare 备用站、家庭探针导入和人工回退命令。

项目已有 CI、Actions 云端调度、artifact 状态恢复及历史 Pages 公网入口；本次代码和扩展 staging 仍待云端双轮、非空公网复核和终端验收。上游列表的许可记录不等同于上游媒体内容授权，现有点播也没有获得插件镜像权限；发布范围继续遵循来源登记。
