# 数据与产物契约

版本：MVP v0.1；更新：2026-12-09。本文包含已落地的本地/云端 MVP 契约与尚待实施的完整目标契约。2026-12-08 手动云端检测、artifact 恢复及首次 Pages 发布/公网复核是历史记录。2026-12-09 本地 `local-public` staging 已完成扩展双轮采集，但新版本尚未发布；夜神仅补充魔都单集终端样本。下文契约示例域名、频道和结果均为虚构；本地能力和记录见[本地运行说明](04-local-run.md)，云端操作见[云端部署说明](05-cloud-deployment.md)。总体规则见[总体设计](01-system-design.md)。

## 1. 契约通用规则

- 自有数据包含 `schema_version: 1`；客户端订阅按目标客户端规范输出，不注入可能不兼容的业务字段。
- 时间以 RFC3339 UTC 存储；时区信息用于界面与调度，不改变排序时间戳。
- ID 为稳定小写 ASCII 标识，原始中文名单独存储。已有 ID 不随展示名变化。
- 配置、检测报告和状态快照严格验证必填、枚举、长度、数量上限和未知字段；源配置中的未知字段由适配器按总体设计处理。
- 密钥来自环境，不写入 YAML。公开产物删除私有字段，错误信息使用枚举码与脱敏摘要。
- 所有网络目标带 `revision`；播放地址或有效请求头变化后，旧媒体证据不可无条件复用。

## 2. 当前目录与目标状态存储

当前主要目录如下；独立 publisher、schema 文件及插件适配子包尚未实现：

```text
livevideo/
  README.md
  docs/
  pyproject.toml
  requirements-ci.txt
  .github/workflows/
    ci.yml                  # 只读配置与测试检查
    cloud.yml               # 默认分支检测与可选 Pages 发布
  config/
    sources.yaml
    policy.yaml
    clients.yaml
    channels.yaml
  src/livevideo/
    cli.py
    cloud_state.py
    registry.py
    fetcher.py
    normalize.py
    probes.py
    vod.py
    health.py
    builder.py
    pipeline.py
    report.py
    util.py
  tests/
  scripts/
    cloud.py                # base URL、短期恢复、可用条目门禁、快照导出与公网复核
  state-artifact/           # CI 只导出无 URL 的健康快照，不提交
  .work/                    # 本地临时工作目录，不提交
  dist/                     # 经过验证的公开产物，不含私有状态
```

本地私有工作数据为 `.work/state/snapshot.json`、`sources.json`、`latest-run.json` 和 `.work/candidate/candidate.json`，包含来源缓存和诊断，不作为静态站点公开。媒体样本在每次检测后清理。

当前跨 Actions 轮次恢复使用以下短期 artifact；二者均由 `cloud.yml` 设置 `retention-days: 7`，不构成长期持久化：

历史运行 `47996697116` 已确认两类 artifact 恢复成功，随后导出11条合格直播线路。首次公开发布由 `47997812362` 独立完成并通过工作流公网文件比对；恢复成功本身仍不代表某 artifact 曾发布。该历史版本统一点播为 `sites: []`；当前原生点播已有独立功能及媒体门禁，不能将首发状态当作本次扩展的结果。

首发 Pages 版本为 `20261208T055432Z-68bcd57a`，当时保留3个版本，13条候选中导出12条 M3U 线路、4个来源配置通过；工作流与本机各自逐字节复核了16个公开根/当轮版本文件。该记录不表示当前公网版本，计数只对应历史网络、修订与抽样。

| artifact | 布局与写入条件 | 恢复用途与限制 |
| --- | --- | --- |
| `health-state` | 唯一文件 `health-snapshot.json`；采集步骤已开始且产生快照后，即使门禁或构建失败也尝试校验和导出 | 恢复至 `.work/state/snapshot.json`，只保留健康计数和修订证据，不带来源 URL、请求头或凭据 |
| `release-site` | 已通过 `livevideo verify` 的 `dist/`；仅成功检测构建才上传 | 恢复至 `dist/` 作为构建历史，并供可选 Pages job 使用；恢复不代表该版本曾公网发布 |

`health-state` 校验要求 `schema_version: 1` 与对象类型的 `targets`，最多 50,000 个目标、2 MiB JSON、40 层嵌套；拒绝 URL 文本、URL/请求头/凭据类字段、非有限数字及不支持的数据类型。导出时移除可由 `revisions` 恢复的重复 `networks` 视图。此 artifact 不上传 `sources.json`、来源响应缓存、完整候选或原始媒体；云端来源失联时没有跨运行的来源缓存兜底。

恢复只查询同仓库、默认分支、`cloud.yml` 最近已完成的 `schedule` / `workflow_dispatch` 运行（排除当前运行，结论为 success 或 failure），分别选取未过期的同名 artifact。ZIP 拒绝目录穿越、重复路径和符号链接，限制 20,000 文件与 550 MiB；健康包必须仅包含上述一个文件，站点包必须再次通过 manifest 校验并与本轮 `base_url` 匹配。不匹配的站点不恢复；健康状态校验失败则中止恢复步骤，不能静默信任。无可用 artifact 时从空状态开始并重新累积连续计数。

以下 `pipeline-state` 分支布局为后续设计，当前尚未写入 Git 状态分支：

```text
state/snapshot.json
state/source-revisions.json
state/releases.json
state/latest-snapshots/
state/observations/YYYY-MM-DD/{run_id}.jsonl.gz
state/daily/YYYY-MM-DD.json
```

此长期目标快照只保存恢复必需字段；媒体字节、完整 HTTP 响应和个人凭据不进入分支。当前 `state_branch` 配置只是预留，尚无分支读写、CAS、轮换或持久发布日志。

## 3. 来源登记 sources.yaml

当前登记11个来源：非凡、百度、魔都、U酷、最大5个 `vod_native`；qist、高天流云2个 `vod_config` 引用；国内人工清单1个启用直播来源及3个停用直播来源。人工清单归一化得到48个频道条目、59条候选线路。`local-public` staging 第二轮（release `20261209T013107Z-488e1548`，base-state 指向首轮 `20261209T012746Z-0fbab61d`）有45个频道条目、52条线路通过当前两轮门禁，5个原生点播站的 config/catalog/search/detail/resolve/media/decode 阶段均连续通过2轮。候选与本地门禁数量均不等于公网已发布数量；该构建 `last_published_at=null`，base URL 为 `http://127.0.0.1:18766/`。国内 M3U 输入取自本地 checkout 字节，API 与媒体为实际网络抽样；清单及点播 API 的地址和发现仓库见[来源地址与溯源台账](07-source-provenance.md)，不完整的逐线路来源明确列为未知。

```yaml
schema_version: 1
sources:
  - id: vod_demo
    name: 示例点播来源
    kind: vod_config
    enabled: true
    url: https://vod.example.com/config/main.json
    origin_repository: https://github.com/example/vod-demo
    adapter: fongmi_config_v1
    publication: reference
    redistribution: reference_only
    priority: 50
    client_profiles: [fongmi-tv]
    network_profiles: [cloud-public]
    allowed_hosts: [vod.example.com, media.example.com]
    media_allowed_hosts: []
    validation:
      config: true
      api_sample: false
      media_sample: false
      sample_keyword: 示例

  - id: live_demo
    name: 示例直播列表
    kind: live_m3u
    enabled: true
    url: https://live.example.com/channels.m3u
    adapter: m3u_v1
    publication: adapted
    redistribution: permitted
    priority: 50
    client_profiles: [fongmi-tv]
    network_profiles: [cloud-public, home-v4]
    allowed_hosts: [live.example.com, stream.example.com]
    media_allowed_hosts: [stream.example.com]
    media_allowed_ports: [80, 443, 8080]
    validation:
      config: true
      api_sample: false
      media_sample: true
```

| 字段 | 规则 |
| --- | --- |
| id | 仓库内唯一，`^[a-z][a-z0-9_]{1,63}$` |
| kind | `vod_config / vod_native / live_m3u / live_txt`；`vod_native` 为无插件的 type=1 原生 JSON API |
| adapter | 已注册适配器 ID，不能从输入下载并执行自定义代码 |
| publication | `reference / snapshot / adapted` |
| source_category | `aggregator / automatic`；重复资源优先聚合站 |
| source_origin | 聚合站固定为 `https://0.12yue.de5.net/`；自动获取记录发现入口 |
| redistribution | `reference_only / permitted / own`；snapshot 与 adapted 必须有可追溯依据 |
| priority | 0～100，越大优先；仅在检测能力与网络匹配后比较 |
| allowed_hosts | 精确 host 白名单；新增 CDN 先进入待审列表，不默认允许任意跳转 |
| media_allowed_hosts | 精确媒体域名白名单；HLS 变体、分片、key/map 仍逐次校验 |
| media_allowed_ports | 来源级媒体端口白名单，省略为 `[80, 443]`；1～100个不重复的1～65535整数，拒绝布尔值；只影响媒体请求，配置/API来源 URL 仍限80/443 |
| limit_entries | 单来源进入本地标准模型的数量上限；reference 点播不会因此截断客户端读取的原始配置 |
| client_profiles | 候选兼容目标；是否已验收由 clients.yaml 的版本记录决定 |
| network_profiles | 声明适用网络；检测环境不满足时不计故障 |
| validation | 能力与抽样开关；false 显示未验证，不能默认 pass |

`reference` 可仅保留原入口，健康报告公开来源修订哈希；`snapshot` 需归一化依赖；`adapted` 需转换成自有标准模型。未经确认的公开仓库不因为“可访问”自动获得 `permitted`。

`vod_native` 由本项目生成不带 JAR/JS 的站点配置，以 adapted 模式进入统一门禁；要求 API 与媒体抽样均启用，媒体主机和端口已登记。生产 `vod_config` 只有聚合站且本轮解析通过的 reference 可提供独立入口；自动获取完整配置（现有 qist/gao）仅诊断，不进入订阅。snapshot/adapted 完整配置缺少依赖闭包适配，生产流水线阻止公开。当前直播支持已授权 adapted 模式，reference 直播仅诊断。新本地报告中的聚合配置快照和自动获取准入另见[两类来源与准入](10-source-categories.md)。

每次请求和重定向均重新检查精确主机、允许端口及 DNS 结果；DNS 返回任一私网、回环、保留或多播地址即拒绝。连接固定到本次校验过的 IP，HTTPS 保留原主机名的 SNI 与证书验证；非标准端口登记继续受这些限制。HLS 变体、密钥、初始化文件和媒体分片使用相同来源白名单逐次读取，媒体工具只处理受控下载的本地样本。

## 4. 策略 policy.yaml

```yaml
schema_version: 1
timezone: Asia/Shanghai
target_network: cloud-public
state_branch: pipeline-state
health:
  fail_threshold: 3
  recover_threshold: 2
  config_ttl_seconds: 21600
  reachability_ttl_seconds: 21600
  api_ttl_seconds: 108000
  media_ttl_seconds: 172800
  terminal_ttl_seconds: 604800
  vod_snapshot_max_age_seconds: 259200
  reference_unreachable_max_age_seconds: 21600
  live_snapshot_max_age_seconds: 86400
limits:
  max_channels: 200
  max_lines: 400
  http_concurrency: 8
  host_concurrency: 2
  media_concurrency: 2
  light_wall_timeout_seconds: 15
  media_wall_timeout_seconds: 20
  config_max_bytes: 10485760
  light_line_max_bytes: 65536
  media_line_max_bytes: 8388608
  normal_run_max_bytes: 209715200
  daily_run_max_bytes: 838860800
  normal_run_max_seconds: 1800
  daily_run_max_seconds: 2700
sampling:
  media_per_normal_run: 20
  media_per_daily_run: 80
  vod_items_per_source: 2
publication:
  max_site_file_bytes: 20971520
  max_site_total_bytes: 524288000
  max_lines_per_channel: 3
  reject_drop_ratio_above: 0.30
  keep_release_days: 7
  max_kept_releases: 84
```

以上为完整目标参数示例。当前 `config/policy.yaml` 默认 `target_network: local-public`，直播媒体样本为80/100条、整轮墙钟为600/1200秒；云端工作流通过 CLI 显式指定 `--network cloud-public --probe-id github-actions`。本地默认探针为 `local-cli`；两种网络和探针历史不能换标签复用。原生点播逐站执行一个样本的媒体抽检，不占直播抽样名额。未来有家庭数据后再显式选择对应 home profile；没有目标网络的新鲜媒体证据时不显示家庭可用结论。

当前 `cloud.yml` 调度为 UTC `17 */2 * * *` 的12次 light，加 UTC `43 19 * * *`（北京时间次日03:43）的一次 daily。每日合计13个计划任务，每个任务顺序执行两轮 `collect`，再运行 `check-usable` 和 `build`；两轮使用不同 run ID，不复用一次请求当作两份证据。手动模式默认 daily；该新版编排与长期调度仍待真实云端验收。

云端 `base_url` 默认按 `GITHUB_REPOSITORY` 计算 GitHub Pages 根站点或项目子路径；仓库变量 `PUBLIC_BASE_URL` 可覆盖，但必须为无凭据、query 和 fragment 的 HTTPS 地址。`publish_pages` 手动输入默认 false；手动设 true 或仓库变量 `ENABLE_PAGES_PUBLISH=true` 才开启独立发布 job，检测本身没有 Pages 写权限。

部署记录：仓库变量 `ENABLE_PAGES_PUBLISH=true` 已于北京时间 2026-12-08 13:59:26 写入并读回复核；cron 已配置且工作流 active，但下一次自然 schedule 尚未观察到。该运行状态不改变上面的显式发布开关契约，也不视作定时执行已经验收。

## 5. 客户端 clients.yaml

```yaml
schema_version: 1
profiles:
  - id: fongmi-tv
    family: FongMi/TV
    tested_version: null
    tested_device: null
    accepted_at: null
    candidate_capabilities:
      depot: true
      site_jar: true
      m3u: true
      txt_live: true
    verified_capabilities: []
    publication_origins_verified: []
```

`candidate_capabilities` 仅表示按对应文档实现的目标；`verified_capabilities` 需要记录测试版本、设备和用例结果后才增加。必须验证：多仓首项、统一配置、站点 key、单站 JAR、播放头、相对路径、直播多线路和实际域名。

## 6. 标准模型

### 6.1 来源修订 SourceRevision

| 字段 | 含义 |
| --- | --- |
| source_id | 对应来源登记 ID |
| fetched_at / validated_at | 拉取时间与最近校验时间 |
| effective_url | 最终配置位置，私有状态使用；公开报告脱敏 |
| revision | 规范化前内容 SHA-256；条件请求未变化时沿用 |
| etag / last_modified | 条件请求依据，不作为内容身份唯一依据 |
| dependency_manifest | 已知依赖的原始位置、类型、哈希、大小与发布路径 |
| unresolved_dependencies | 不能枚举/快照的外部依赖及原因 |
| snapshot_path / expires_at | 最近可用快照位置与有效期 |
| publication | 该修订实际使用的 reference/snapshot/adapted 模式 |

内容未变的 304 可刷新“上游配置校验时间”，不能刷新未执行的功能和媒体时间。配置文件变更后逐站比较适配修订，避免无关站点全量重置，也不能让修改后的站点继承旧播放结论。

### 6.2 点播站点 VodSite

| 字段 | 含义 |
| --- | --- |
| site_id | 来源命名空间与原 key 组成的稳定 ID |
| source_id / original_key | 来源追溯 |
| name / type / api | 客户端站点配置语义；type 由客户端适配器解释 |
| jar / ext | 已处理依赖，或原始可解释参数 |
| revision | 与功能有关的配置与依赖修订 |
| supported_stages | 可以真实执行的 config/reachability/catalog/search/detail/resolve/media/decode/terminal |
| compatibility | client profile 的 supported/unverified/incompatible 及原因 |
| merge_mode | `independent / unified` |
| dependencies | JAR、脚本、规则、解析器、头部和外部服务清单 |

`VodSite` 是内部模型，公开 `sites` 数组只输出客户端认识的字段。未知或全局冲突站点保留在独立配置，不自动写入统一配置。

### 6.3 频道 Channel

```json
{
  "channel_id": "demo-news-cn",
  "name": "示例新闻",
  "region": "CN",
  "edition": "main",
  "group": "示例分组",
  "aliases": ["示例新闻高清"],
  "epg_id": null,
  "logo": null,
  "line_ids": ["ln_4f3c9a"]
}
```

名称别名在 `channels.yaml` 人工维护；模糊匹配仅提出候选映射，不直接合并不同地区和内容版本。

### 6.4 线路 LiveLine

```json
{
  "line_id": "ln_4f3c9a",
  "channel_id": "demo-news-cn",
  "source_ids": ["live_demo"],
  "url": "https://stream.example.com/news/index.m3u8",
  "headers": {"User-Agent": "ExampleTV/1.0"},
  "protocol": "hls",
  "revision": "sha256:example",
  "network_profiles": ["cloud-public", "home-v4"],
  "known_expires_at": null,
  "enabled": true
}
```

默认 line_id 取频道 ID、完整 URL、规范化头部名及值、协议选项的 SHA-256 截断标识。规范化不更改签名 URL 的参数顺序与编码；删除 token 等会影响访问的参数属于禁止行为。

签名地址适配器可提供稳定 identity，但仍对 URL/头部变化生成新 revision；媒体状态键包含 revision。M3U 注释和 TXT 分隔符在导出时按格式转义，包含换行或非法分隔的名称先拒绝/清洗并记录。

## 7. 检测证据 Observation

```json
{
  "schema_version": 1,
  "run_id": "20261208T021700Z-cloud-public-light",
  "target_id": "ln_4f3c9a",
  "target_revision": "sha256:example",
  "probe_id": "gha-linux-01",
  "network_profile": "cloud-public",
  "stage": "media",
  "result": "pass",
  "checked_at": "2026-12-08T02:18:00Z",
  "expires_at": "2026-12-10T02:18:00Z",
  "duration_ms": 1250,
  "bytes_read": 524288,
  "error_code": null,
  "evidence": {"audio_streams": 1, "video_streams": 1, "decoder_checked": false}
}
```

枚举：

| 字段 | 取值 |
| --- | --- |
| stage | config/reachability/catalog/search/detail/resolve/media/decode/terminal |
| result | pass/fail/inconclusive/skipped/unsupported |
| error_code | fetch_timeout/http_error/rate_limited/invalid_config/dependency_missing/adapter_error/empty_result/resolve_failed/media_unreadable/decode_failed/network_unsupported/runtime_unsupported/skipped_budget/run_aborted/expired_target，或 null |

缺少探针能力为 `unsupported`；跑完预算未轮到为 `skipped`；已经获取部分结果但不足判断为 `inconclusive`。429 遵守退避后仍无法检查时记 `inconclusive/rate_limited`，不据此累计内容故障；持续限流可单独触发来源降频。

去重键为 `(run_id, target_id, target_revision, probe_id, stage)`，同轮重试只生成一个最终结果。任务取消未执行的条目保留原状态并标记此次未覆盖，不能批量写 fail。

外部探针报告至少包含 schema、probe ID、生成时间、run ID 和 observations。导入只接受登记探针及目标，拒绝未来时钟超出 5 分钟、超大数据和重复轮次；使用报告内检测时间，不能用上传时间刷新旧结果。

## 8. 状态快照 HealthSnapshot

状态键：`target_id + target_revision + network_profile + stage`，不同实际探针明细保留，只有能力相同且属于同一网络 profile 才能按策略归并。

```json
{
  "schema_version": 1,
  "state_revision": "st_00042",
  "last_processed_runs": ["20261208T021700Z-cloud-public-light"],
  "targets": {
    "ln_4f3c9a": {
      "revision": "sha256:example",
      "manual_enabled": true,
      "networks": {
        "cloud-public": {
          "aggregate_status": "healthy",
          "required_stages": ["config", "media"],
          "stages": {
            "media": {
              "last_result": "pass",
              "last_checked_at": "2026-12-08T02:18:00Z",
              "expires_at": "2026-12-10T02:18:00Z",
              "consecutive_passes": 2,
              "consecutive_failures": 0
            }
          }
        }
      }
    }
  }
}
```

示例省略其他阶段；实际验证器根据 `required_stages` 要求存在对应结果，不能用这份不完整示意直接当生产快照。channel 的 config 证据来自当前有效来源修订关联，media 证据属于线路；聚合器需要保存关联，不凭空复制时间。

阶段内部另存 `last_probed_at`，对 pass/fail/inconclusive/unsupported 的实际尝试更新时间，预算跳过不刷新。媒体抽样以此轮换，避免永久不支持的候选长期占用名额；此时间不替代 `last_checked_at`、连续成功计数或证据 TTL。

公开状态与字段：

| 状态 | 展示 | 是否进入稳定推荐 |
| --- | --- | --- |
| unknown | 未验证 | 否；可保留独立入口或候选列表 |
| healthy + fresh | 对应阶段抽检通过 | 满足目标网络与输出能力时是 |
| degraded + fresh | 出现失败/覆盖不足 | 仅在没有更好线路且符合保留策略时作为明确标记的备用 |
| quarantined | 连续失败，已隔离 | 否 |
| disabled | 人工停用 | 否，不能回退恢复 |
| 任意状态 + stale | 检测过期 | 不显示新鲜通过，可在快照保留期内暂留并提示 |

阶段的 required 集合由能力决定，不能因没有 media 能力就把“配置有效”解释成“媒体已验证”；公开 `verified_level` 显示 config/function/media/terminal 中实际取得的层级。

层级映射：config 只表示来源配置及声明依赖有效；function 表示该站点声明为必需的 catalog/search/detail/resolve 阶段全部新鲜通过，不支持搜索时必须预先在能力配置中声明；media 表示当前网络与修订的媒体样本通过；terminal 表示指定设备/客户端的实播样本通过。reachability、decode 分别作为阶段事实展示，不单独提升为 function 或 terminal。各阶段证据并列保留，最高层级不能掩盖其他阶段近期失败。

各输出的门禁阶段：

| 输出对象 | 发布必需 | 进入稳定推荐必需 | 不满足时 |
| --- | --- | --- | --- |
| 聚合站完整配置 | 生产 reference 必须本轮 config 解析通过；新报告快照须完整、结构有效且哈希匹配 | 仅展示“配置有效”；只有相应阶段通过才提升播放层级 | 解析失败不纳入；自动获取完整配置没有逐站播放证据时仅诊断 |
| 统一原生点播站点 | config/catalog/search/detail/resolve/media/decode 全部新鲜通过，且为兼容的 unified 站点 | 同网络和修订下，各必需阶段连续两轮通过，api_sample 与 media_sample 均启用 | 缺 API、媒体或解码证据时不进入统一 sites；不凭地址提取代替媒体验证 |
| 直播稳定主线路 | 当前来源 config、线路 config/reachability/media/decode 全部新鲜通过 | 目标网络与修订匹配，各必需阶段连续通过达到阈值 | 仅轻量通过留在诊断；缺工具或解码证据不足不能导出 |

声明的必需阶段不能由本轮失败后临时删除来规避门禁，变更需人工配置修订。terminal 记录为附加实际验证，未取得时不阻塞一般发布，但不得展示终端已通过。

当前直播和原生点播必需阶段均固定包含 media/decode；缺 FFmpeg、样本截断或本轮没轮到抽样，都不能降低必需阶段。第一轮通过只建立一次证据，尚未取得连续两轮通过时不导出。原生点播每站抽检一个分类/搜索/详情与播放样本，不代表全部影片、全部分类或客户端已通过。

## 9. 对外静态产物

### 9.1 路径

| 路径 | 内容 |
| --- | --- |
| /depot.json | 稳定点播多仓入口，内容直接可被已验收客户端读取 |
| /box.json | 首推统一入口：已适配 sites 与同版本自有 lives；多仓第一项 |
| /vod.json | 最新统一点播配置，仅包含已适配项；无项时不生成 |
| /live.m3u | 多线路直播，适配目标客户端的头部与选项表达 |
| /live-primary.m3u | 每频道第一条可用线路，便于通用播放器 |
| /live.txt | 通过客户端验收的 TXT 版本 |
| /health.json | 公开健康报告，不含完整播放 URL 与凭据 |
| /index.html | 状态页，动态计算结果是否过期 |
| /current.json | 给运维/程序读取的当前版本，电视客户端不依赖它 |
| /releases/{release_id}/manifest.json | 当前镜像的产物哈希与元数据 |
| /releases/{release_id}/... | 不可变版本文件、来源配置和允许快照的依赖 |
| /assets/{sha256}/... | 允许镜像的大依赖，按内容哈希去重，不可覆盖 |

路径均相对于部署 `base_url`；GitHub Pages 项目站点可能有 `/repo/` 前缀。多镜像分别渲染绝对依赖地址并分别计算 manifest。

### 9.2 多仓示意

```json
{
  "urls": [
    {
      "name": "我的聚合 · 点播与直播",
      "url": "https://public.example.com/releases/20261208T021700Z-a1b2c3d4/box.json"
    },
    {
      "name": "示例点播 · 原配置",
      "url": "https://vod.example.com/config/main.json"
    }
  ]
}
```

首项始终为自有 box：点播为空时可只提供直播；全部来源到期/禁用时名称改为“维护中”，内容为 `{"sites":[],"lives":[]}`，不保留失效来源凑数。后续 reference 项仅允许本轮解析通过的聚合站配置；qist/gao 自动获取完整配置只作诊断。reference 内容随上游变化，公开报告标记 `externally_mutable: true`，不能称为完整可复现快照；本轮失联或解析失败后不继续发布旧外链。上述格式均需目标客户端实测。

以上为空内容的构建表示。自动云发布额外运行 `scripts/cloud.py check-usable`：启用了非 reference 的原生点播时至少须有一个合格统一站点；启用了直播时至少须有一个合格频道，任一服务为空就停止构建和发布。此门禁按服务类型检查，不要求每个来源都通过；reference 引用不替代统一站点。全部主动禁用或只有 reference 时允许维护性空配置，采集已产生的健康快照仍可在后续门禁失败时导出。

box.json 示意（lives 字段由目标客户端适配器输出）：

```json
{
  "sites": [],
  "lives": [
    {
      "name": "我的聚合直播",
      "type": 0,
      "url": "https://public.example.com/releases/20261208T021700Z-a1b2c3d4/live.m3u"
    }
  ]
}
```

### 9.3 直播示意

```m3u
#EXTM3U
#EXTINF:-1 tvg-id="demo-news-cn" group-title="示例分组",示例新闻
https://stream.example.com/news/index.m3u8
```

```text
示例分组,#genre#
示例新闻,https://stream.example.com/news/index.m3u8
```

示例未包含请求头或备用线路；对应导出器必须按 client profile 编码，不以此简化样例代替真实兼容验证。

### 9.4 发布清单

```json
{
  "schema_version": 1,
  "release_id": "20261208T021700Z-a1b2c3d4",
  "mirror_id": "primary",
  "generated_at": "2026-12-08T02:17:00Z",
  "code_revision": "a1b2c3d4",
  "base_state_revision": "st_00041",
  "base_url": "https://public.example.com/",
  "source_revisions": {"vod_demo": "sha256:example"},
  "files": [
    {"path": "vod.json", "bytes": 1024, "sha256": "example"}
  ],
  "asset_dependencies": [
    {"path": "assets/example/custom_spider.jar", "bytes": 2048, "sha256": "example"}
  ],
  "coverage": {"targets": 100, "executed": 80, "skipped": 20},
  "fallback_source_ids": [],
  "unverified_capabilities": ["android_terminal"]
}
```

manifest 不对自身做递归哈希；清单哈希记录在 `current.json` 与发布日志。`files` 必须覆盖实际版本目录文件，排除 manifest 本身；共享资产用额外的 `asset_dependencies` 数组记录路径、大小和哈希。校验器拒绝目录穿越、重复路径、意外可执行文件和未列明内容；经来源许可且类型登记的 JAR/JS/Python 资产可以发布，但不由发布 job 执行。

### 9.5 健康报告

`health.json` 包含：schema、release ID、生成时间、最近完成的检测 run、最近成功发布时间、目标网络、覆盖率、来源和频道/线路阶段结果、过期时间、失败码及回退信息。

区分 `last_run_finished_at` 和 `last_published_at`。新一轮检测失败但旧订阅仍被保留时，可独立更新健康报告与运维状态，保留 `subscription_release_id` 指向旧订阅；不能把报告版本升级误称订阅成功发布。

上述“订阅失败时独立更新公网健康报告”属于目标设计，当前未实现。当前构建失败保留原本地产物，最近一次采集诊断写入私有 `.work/state/latest-run.json`；公开报告仍随最近成功构建的版本。云端已产生的健康快照可经严格校验后作为 `health-state` 短期保存，但不会单独部署报告或改变公网订阅。

## 10. CLI 与退出契约

以下命令已实现，可从项目目录运行。完整参数以 `python -m livevideo COMMAND --help` 为准：

```text
python -m livevideo validate-config --config config/
python -m livevideo collect --mode light --state .work/state --out .work/candidate
python -m livevideo collect --mode daily --state .work/state --out .work/candidate
python -m livevideo build --input .work/candidate --base-url http://127.0.0.1:8765/ --out dist/
python -m livevideo verify --dir dist/
python -m livevideo run --mode daily --base-url http://127.0.0.1:8765/ --out dist/
python -m livevideo run --mode daily --network cloud-public --probe-id github-actions --mirror-id github-pages --code-revision GITHUB_COMMIT_SHA --base-url https://example.github.io/livevideo/
python -m livevideo serve --dir dist/ --bind 127.0.0.1 --port 8765
```

`collect` 与 `run` 支持 `--probe-id`（默认 `local-cli`）、`--mirror-id`（默认 `local`）和 `--code-revision`（默认 null）。探针 ID 写入检测证据，镜像 ID 与代码修订写入 candidate 并随 manifest 记录构建目标与代码身份。`cloud.yml` 显式传入 `github-actions`、`github-pages` 与本轮 `$GITHUB_SHA`；以上 `GITHUB_COMMIT_SHA` 是待替换的示意值。`build` 使用 candidate 中已记录的元数据，不另行改变它们。

以下命令仅为后续契约，当前 CLI 不提供：

```text
python -m livevideo probe --network home-v4 --targets .work/targets.json --out .work/home-report.json
python -m livevideo import-report --report .work/home-report.json --state .work/state
python -m livevideo rollback --release-id RELEASE_ID --out .work/rollback
```

部署由受控工作流编排，不在来源配置中登记任意 shell 命令。rollback 先生成可审阅候选，应用当前禁用名单后，再进入相同发布门禁。

`scripts/cloud.py` 是 CI 辅助入口，提供 `base-url`、`restore`、`export-state`、`check-usable`、`verify-public`；它通过固定的 GitHub 环境变量读取仓库、默认分支、运行 ID 和临时只读 token，不扩展来源配置的执行能力。`check-usable` 读取 `.work/candidate/candidate.json`，执行服务非空门禁，拒绝时以非零状态终止工作流。`verify-public` 按本轮 manifest 枚举版本文件及实际存在的根文件，加上 `current.json` 和版本 manifest，逐字节比对，最多尝试3次；首发历史记录实际核对16个文件。它只说明公网字节与本轮产物一致，返回 `terminal_verified: false`，不追踪媒体 URL，也不提供自动回退。

退出码：`0` 流水线成功完成；`2` 本地配置或契约错误；`3` 发布门禁拒绝；`4` 工具或运行环境错误。来源局部失败由报告体现，不直接令全部流水线失败。工作流能根据“完成检测但未允许发布”和“检测根本未完成”分别处理。
