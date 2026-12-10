"""离线来源审计页：发现归属、测试覆盖和导出结果分别展示。"""
from __future__ import annotations

from html import escape
import json
from urllib.parse import urlsplit


def render_source_review(data: dict) -> str:
    def e(value):
        return escape(str(value if value is not None else '—'), quote=True)

    def link(url, title=None):
        try:
            parsed = urlsplit(str(url))
            valid = parsed.scheme in {'https', 'http'} and parsed.hostname and not parsed.username and not parsed.password
        except ValueError:
            valid = False
        if not valid:
            return e(title or url)
        return '<a href="' + e(url) + '" target="_blank" rel="noreferrer noopener">' + e(title or url) + '</a>'

    def list_html(items):
        return '<ul>' + ''.join('<li>' + e(item) + '</li>' for item in items) + '</ul>'

    def table(headers, rows, cls=''):
        return '<div class="table-wrap ' + cls + '"><table><thead><tr>' + ''.join('<th scope="col">' + e(h) + '</th>' for h in headers) + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>'

    owners = {'aggregator': '聚合站', 'automatic': '自动获取'}
    legacy_owners = {'user': 'aggregator', 'both': 'aggregator', 'assistant': 'automatic'}
    summary = {owner: {'total': 0, 'eligible': 0, 'rejected': 0} for owner in owners}
    rows = []
    for item in data.get('inventory', []):
        owner = legacy_owners.get(item.get('owner'), item.get('owner', 'automatic'))
        if owner not in owners:
            owner = 'automatic'
        admission = item.get('admission') or {}
        admitted = admission.get('eligible') is True
        admission_state = 'accepted' if admitted else 'rejected'
        summary[owner]['total'] += 1
        summary[owner]['eligible' if admitted else 'rejected'] += 1
        admission_label = ('已纳入 · 配置解析通过' if owner == 'aggregator' else '已纳入 · 访问及播放通过') if admitted else '未纳入'
        admission_reason = admission.get('reason') or '缺少当前准入检测证据。'
        details = '<details><summary>查看地址与证据</summary><div class="detail-body">'
        details += ''.join('<p class="url">' + link(url) + '</p>' for url in item.get('urls', []))
        details += '<p>' + e(item.get('origin_note', '')) + '</p>'
        if admission.get('required_stages'):
            details += '<p>准入检测阶段：' + e('、'.join(admission['required_stages'])) + '</p>'
        if item.get('status') or item.get('reason'):
            details += '<p>原始检测记录：' + e(item.get('status', '')) + '；' + e(item.get('reason', '')) + '</p>'
        details += list_html(item.get('evidence', [])) + '</div></details>'
        rows.append('<tr data-inventory data-owner="' + e(owner) + '" data-admission="' + admission_state + '" data-status="' + e(item.get('status_group', 'untested')) + '" data-kind="' + e(item.get('kind_group', 'other')) + '"><td><strong>' + e(item['name']) + '</strong><small>' + e(item.get('id')) + '</small>' + details + '</td><td><span class="tag ' + e(owner) + '">' + e(owners[owner]) + '</span><small>' + e(item.get('origin')) + '</small></td><td>' + e(item.get('kind')) + '<small>' + e(item.get('size_note', '')) + '</small></td><td>' + e(item.get('tested')) + '<small>' + e(item.get('test_time')) + '</small></td><td><strong class="admission-' + admission_state + '">' + e(admission_label) + '</strong><small>' + e(admission_reason) + '</small></td></tr>')
    # Keep large plugin catalogs inert until the requested page is displayed.
    inventory = table(['来源 / 证据', '来源分类', '资源类型', '实际测试范围', '本次准入与原因'], rows[:100], 'inventory-table')
    inventory += '<template id="inventory-rest"><table><tbody>' + ''.join(rows[100:]) + '</tbody></table></template>'
    admission_rows = []
    for owner, label in owners.items():
        count = summary[owner]
        gate = '完整配置读取并解析成功' if owner == 'aggregator' else '当前访问、站点功能、媒体识别及短时解码通过'
        admission_rows.append('<tr><th scope="row">' + e(label) + '</th><td class="number">' + e(count['total']) + '</td><td class="number">' + e(count['eligible']) + '</td><td class="number">' + e(count['rejected']) + '</td><td>' + e(gate) + '</td></tr>')
    admission_table = table(['来源分类', '去重后候选', '已纳入', '未纳入', '准入要求'], admission_rows, 'admission-summary')
    accepted_count = sum(item['eligible'] for item in summary.values())
    native_rows = ['<tr>' + ''.join('<td>' + e(row.get(k)) + '</td>' for k in ('name', 'round_1', 'round_2', 'outcome')) + '</tr>' for row in data.get('native', [])]
    line_rows = ['<tr>' + ''.join('<td>' + e(row.get(k)) + '</td>' for k in ('name', 'media', 'decode', 'outcome')) + '</tr>' for row in data.get('lines', [])]
    reasons = ['<tr><td>' + e(row['name']) + '</td><td class="number">' + e(row['count']) + '</td><td>' + e(row['meaning']) + '</td></tr>' for row in data.get('line_exclusions', [])]
    history_section = '''<section id="validation"><h2>历史播放检测 · 2026-12-09</h2><p>以下记录保留当时的抽检范围；本次准入以来源台账中的当前证据为准。</p><p>''' + e(data.get('validation_note')) + '''</p><div class="split"><div><h3>原生点播站双轮记录</h3>''' + table(['站点', '第一轮', '第二轮', '当轮结论'], native_rows) + '''</div><div><h3>当轮直播未导出的原因</h3>''' + table(['原因', '条数', '含义'], reasons) + '''<p class="note">按每条线路当时最直接的阻碍归类；部分频道仍有其他合格备线。</p></div></div><details><summary>查看历史直播线路的媒体、解码与导出状态</summary>''' + table(['频道 / 线路', '媒体识别', '短时解码', '当轮导出'], line_rows) + '''</details></section>''' if (native_rows or line_rows or reasons) else ''
    history_nav = '<a href="#validation">历史检测记录</a>' if history_section else ''
    manifests = []
    for group in data.get('manifests', []):
        entries = []
        for row in group.get('entries', []):
            ext = row.get('ext')
            ext_html = '' if ext is None else '<small>ext: ' + (link(ext) if isinstance(ext, str) else e(json.dumps(ext, ensure_ascii=False))) + '</small>'
            entries.append('<tr><td>' + e(row.get('name')) + '</td><td>' + e(row.get('type')) + '</td><td class="url">' + link(row.get('api', '')) + ext_html + '</td></tr>')
        manifests.append('<details class="manifest"><summary>' + e(group['name']) + ' · ' + e(len(entries)) + ' 个清单子项</summary><p>' + e(group['note']) + '</p>' + table(['清单名称', 'type', 'API / 适配标识'], entries) + '</details>')
    findings = ''.join('<article><h3>' + e(row['title']) + '</h3><p>' + e(row['body']) + '</p></article>' for row in data.get('findings', []))
    facts = ''.join('<tr><th scope="row">' + e(row['label']) + '</th><td>' + e(row['value']) + '</td><td>' + e(row['note']) + '</td></tr>' for row in data.get('facts', []))
    provenance_rows = ['<tr><td><strong>' + e(row.get('category')) + '</strong></td><td>' + link(row.get('url', ''), row.get('source')) + '</td><td>' + e(row.get('scope')) + '</td><td>' + e(row.get('method')) + '</td></tr>' for row in data.get('provenance', [])]
    provenance = table(['来源类别', '出处', '纳入内容', '获取方式与边界'], provenance_rows, 'provenance-table')
    evidence = ''.join('<li>' + link(row['url'], row['name']) + '</li>' for row in data.get('external_evidence', []))
    def download(row):
        path = str(row['path'])
        if not path or any(char in path for char in (':', '\\', '\n', '\r')) or path.startswith('/') or '..' in path.split('/'):
            return e(row['name'])
        return '<a href="' + e(path) + '" download>' + e(row['name']) + '</a>'

    downloads = ''.join(download(row) for row in data.get('downloads', []))
    return '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><link rel="icon" href="data:,"><title>TVBox 来源与检测审计</title>
<style>
:root{font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif;color:#24372d;background:#f5f7f4;line-height:1.65;font-size:15px;--muted:#53665b;--green:#19543b;--line:#d7e1d8;--light:#e9f0ea}*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:74px}body{margin:0}main,header,.nav-inner,footer{max-width:1360px;margin:auto;padding:0 36px}header{padding-top:48px;padding-bottom:30px}h1{font-size:32px;line-height:1.3;letter-spacing:-.02em;margin:0 0 16px;text-wrap:balance}h2{font-size:23px;line-height:1.4;margin:0 0 12px;letter-spacing:-.015em}h3{font-size:16px;margin:0 0 8px}p{margin:0 0 14px;max-width:75ch}a{color:var(--green);text-underline-offset:4px}a:hover{text-decoration-thickness:2px}a:focus-visible,summary:focus-visible,select:focus-visible,input:focus-visible,button:focus-visible{outline:3px solid #478360;outline-offset:3px}::selection{background:#c3dfcd;color:#163d28}input{caret-color:var(--green)}.lede{font-size:18px;max-width:72ch}.muted,small{color:var(--muted)}small{display:block;font-size:12px;line-height:1.65;margin-top:5px}.meta{display:flex;flex-wrap:wrap;gap:8px 24px;font-size:13px;color:var(--muted)}nav{position:sticky;top:0;background:#f5f7f4;z-index:5;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}.nav-inner{display:flex;gap:30px;overflow:auto}nav a{font-size:14px;text-decoration:none;padding:14px 0;white-space:nowrap}nav a:hover{color:#103b27}section{padding-top:40px;padding-bottom:10px;scroll-margin-top:30px}.facts{background:#fff;border-block:1px solid var(--line)}.facts th{width:24%;background:none}.facts td:nth-child(2){width:21%;font-weight:650}.findings{display:grid;grid-template-columns:1fr 1fr;column-gap:48px}.findings article{padding:22px 0;border-top:1px solid var(--line)}.findings article p{font-size:14px;margin:0}.table-wrap{overflow:auto;border:1px solid var(--line);background:white;scrollbar-color:#a9bdb0 #f0f4ef;scrollbar-width:thin}table{width:100%;border-collapse:collapse;text-align:left;font-size:14px}th,td{padding:13px 16px;border-bottom:1px solid #e1e8e1;vertical-align:top}thead th{background:var(--light);font-weight:600;font-size:12px;color:#42594b;position:sticky;top:0;z-index:1}tr:last-child td,tr:last-child th{border-bottom:0}tbody tr:hover{background:#f6f9f5}.number{font-variant-numeric:tabular-nums}.toolbar{display:flex;flex-wrap:wrap;align-items:end;gap:12px;margin:22px 0 12px}.toolbar label{font-size:12px;color:var(--muted)}input,select,button{font:inherit;font-size:14px;border:1px solid #b9c9bc;border-radius:6px;background:#fff;color:#24372d;padding:9px 12px;min-height:42px}input,select{display:block;margin-top:5px}input{width:290px}input::placeholder{color:#586c60}select{min-width:145px}button{cursor:pointer;background:var(--light)}button:hover{background:#dce8df}.filter-count{font-size:13px;margin:0 0 12px;color:var(--muted)}.inventory-table{max-height:680px}.provenance-table table{min-width:900px}.provenance-table th:nth-child(1){width:16%}.provenance-table th:nth-child(2){width:22%}.provenance-table th:nth-child(3){width:28%}.provenance-table th:nth-child(4){width:34%}.inventory-table table{min-width:1040px;table-layout:fixed}.inventory-table th:nth-child(1){width:23%}.inventory-table th:nth-child(2){width:16%}.inventory-table th:nth-child(3){width:15%}.inventory-table th:nth-child(4){width:21%}.inventory-table th:nth-child(5){width:25%}.tag{display:inline-block;font-size:12px;padding:2px 7px;border-radius:4px;background:#eaf0ea;color:#2b503b}.tag.user{background:#edf0fb;color:#3c4b7c}.tag.unknown{background:#f4eddf;color:#72572d}details{margin-top:9px}summary{cursor:pointer;color:var(--green);font-size:13px;max-width:fit-content}summary:hover{text-decoration:underline;text-underline-offset:3px}.detail-body{padding:12px 0;font-size:12px}.detail-body ul{padding-left:18px}.url{overflow-wrap:anywhere;word-break:break-word}.split{display:grid;grid-template-columns:1fr 1fr;gap:28px}.split .table-wrap{max-height:510px}.split table{min-width:550px}.manifest{border-top:1px solid var(--line);padding:14px 0}.manifest summary{font-size:15px;font-weight:600}.manifest p{font-size:13px;margin-top:14px}.manifest .table-wrap{max-height:420px}.downloads{display:flex;flex-wrap:wrap;gap:12px 24px;margin:18px 0}.empty{padding:30px;background:white;border:1px solid var(--line)}[hidden]{display:none!important}.note{font-size:13px;color:var(--muted)}footer{margin-top:44px;padding-top:22px;padding-bottom:44px;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}@media(max-width:760px){header,main,.nav-inner,footer{padding-left:18px;padding-right:18px}header{padding-top:30px}h1{font-size:26px}.lede{font-size:16px}.nav-inner{gap:24px}.findings,.split{grid-template-columns:1fr}.findings{gap:0}section{padding-top:30px}.facts table{min-width:640px}input{width:100%}.toolbar label:first-child{width:100%}.toolbar label{flex:1}select{width:100%;min-width:130px}.inventory-table{max-height:600px}}@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}@media print{nav,.toolbar{display:none}.table-wrap{max-height:none!important;overflow:visible}main,header,footer{padding:0}section{break-inside:avoid}.inventory-table table{min-width:0;font-size:10px}.split{display:block}}
.pager{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:16px 0;font-size:13px}.pager button:disabled{cursor:default;opacity:.45}.split>*{min-width:0}.tag.aggregator{background:#edf0fb;color:#3c4b7c}.admission-rejected{color:#79512c}.admission-accepted{color:var(--green)}.admission-summary{margin:22px 0}.admission-summary table{min-width:680px}.admission-summary th:first-child{white-space:nowrap}
@media(max-width:760px){.facts table{min-width:0}.facts tr{display:grid;grid-template-columns:46% 54%;padding:12px 14px;border-bottom:1px solid var(--line)}.facts th,.facts td{width:auto!important;padding:0;border:0}.facts td:nth-child(3){grid-column:1/-1;color:var(--muted);font-size:12px;margin-top:8px}.facts tr:last-child{border-bottom:0}}
</style></head><body><header><h1>TVBox 来源与检测审计</h1>
<p class="lede">数据源分为聚合站与自动获取两类，重复来源统一归入聚合站。</p>
<p>聚合站须完整读取并解析配置；自动获取须通过访问和播放检测。下方分别列出已纳入来源与未通过的候选，保留具体原因及证据。</p>
<div class="meta"><span>整理时间：''' + e(data.get('generated_at')) + '''</span><span>''' + e(data.get('publication_note', '本地报告 · 未推送或发布')) + '''</span><span>''' + e(data.get('snapshot_note')) + '''</span></div></header>
<nav aria-label="页面导航"><div class="nav-inner"><a href="#answer">分类与准入</a><a href="#provenance">来源出处</a><a href="#inventory">全部来源台账</a>''' + history_nav + '''<a href="#manifests">配置内部清单</a><a href="#evidence">证据与范围</a></div></nav><main>
<section id="answer"><h2>两类来源，分别验收</h2><p>以下数量来自本次去重后的台账。聚合站解析通过表示配置可读；自动获取的播放通过表示当前样本可访问、可解码。</p>''' + admission_table + '''<p class="note">''' + e(data.get('source_check_note', '未通过检测或证据已过期的来源保留在候选台账，不进入已纳入列表。')) + '''</p><details><summary>查看来源提取范围与历史审计</summary><div class="table-wrap facts"><table><tbody>''' + facts + '''</tbody></table></div><div class="findings">''' + findings + '''</div></details></section>
<section id="provenance"><h2>来源出处</h2><p>聚合站包括从 0.12yue.de5.net 读取并展开的配置、直播清单及内部站点；自动获取来自此前助手获取的公开来源。同一来源重复出现时只保留聚合站分类，其他发现记录合并为证据。</p>''' + provenance + '''</section>
<section id="inventory"><h2>全部来源台账</h2><p>按来源分类、资源类型和准入结果筛选。未纳入项显示当前阻碍；相同地址的镜像和重复发现记录不会增加独立来源数量。</p>
<div class="toolbar"><label>搜索来源<input id="query" type="search" placeholder="名称、域名、失败原因…" autocomplete="off"></label><label>来源分类<select id="owner"><option value="all">全部分类</option><option value="aggregator">聚合站</option><option value="automatic">自动获取</option></select></label><label>资源类型<select id="kind"><option value="all">全部类型</option><option value="api">原生 API</option><option value="config">点播配置</option><option value="live">直播清单</option><option value="plugin">插件 / 规则站点</option><option value="other">目录 / 工具 / 项目</option></select></label><label>准入结果<select id="admission"><option value="all">全部结果</option><option value="accepted">已纳入</option><option value="rejected">未纳入</option></select></label><button id="reset" type="button">重置筛选</button></div>
<p id="filter-count" class="filter-count" aria-live="polite">台账共 ''' + e(len(rows)) + ''' 项 · 已纳入 ''' + e(accepted_count) + ''' 项</p>''' + inventory + '''<div class="pager"><button id="previous-page" type="button" disabled>上一页</button><span id="page-count" aria-live="polite">每页 100 项</span><button id="next-page" type="button" disabled>下一页</button></div><p class="empty" id="empty" hidden>没有匹配的来源，请清除关键词或重置筛选。</p><noscript><p>未启用 JavaScript；显示前 100 项。完整台账可通过下方 JSON 下载。</p></noscript></section>
''' + history_section + '''
<section id="manifests"><h2>完整配置内部有什么</h2><p>这些是完整配置里的原始站点项，逐项列出便于核对遗漏。它们不计入已验证播放源。相同 key、镜像、搜索入口和运行时插件会造成清单数与可用数不同。</p>''' + ''.join(manifests) + '''</section>
<section id="evidence"><h2>证据与验证范围</h2>''' + list_html(data.get('limitations', [])) + '''<div class="downloads">''' + downloads + '''</div><ul>''' + evidence + '''</ul><p class="note">页面可离线打开。链接只用于查看来源，页面不会执行上游 JAR / JavaScript / Python 插件，也不会自动播放或加载远程媒体。</p></section>
</main><footer>LiveVideo · 来源审计报告。播放检测是有限样本在特定网络、时间的结果，长期稳定性和电视端兼容需要独立验证。</footer>
<script>
const body=document.querySelector('.inventory-table tbody');
const rows=[...body.querySelectorAll('[data-inventory]'),...document.getElementById('inventory-rest').content.querySelectorAll('[data-inventory]')];
const fields=['query','owner','kind','admission'].map(id=>document.getElementById(id));
rows.forEach(row=>row.dataset.query=row.textContent.toLocaleLowerCase());
let pageIndex=0;const pageSize=100;let matching=rows;
function renderPage(){const pages=Math.max(1,Math.ceil(matching.length/pageSize));pageIndex=Math.min(pageIndex,pages-1);body.replaceChildren(...matching.slice(pageIndex*pageSize,(pageIndex+1)*pageSize));document.getElementById('previous-page').disabled=pageIndex===0;document.getElementById('next-page').disabled=pageIndex>=pages-1;document.getElementById('page-count').textContent='第 '+(pageIndex+1)+' / '+pages+' 页 · 每页 '+pageSize+' 项';document.querySelector('.inventory-table').scrollTop=0;}
function filter(){const q=fields[0].value.trim().toLocaleLowerCase();matching=rows.filter(row=>(!q||row.dataset.query.includes(q))&&fields.slice(1).every(node=>node.value==='all'||row.dataset[node.id]===node.value));const accepted=matching.filter(row=>row.dataset.admission==='accepted').length;pageIndex=0;document.getElementById('filter-count').textContent='匹配 '+matching.length+' / '+rows.length+' 项 · 已纳入 '+accepted+' 项';document.getElementById('empty').hidden=matching.length!==0;renderPage();}
fields.forEach(node=>node.addEventListener(node.id==='query'?'input':'change',filter));
document.getElementById('reset').addEventListener('click',()=>{fields[0].value='';fields.slice(1).forEach(node=>node.value='all');filter();fields[0].focus();});
document.getElementById('previous-page').addEventListener('click',()=>{pageIndex--;renderPage();});
document.getElementById('next-page').addEventListener('click',()=>{pageIndex++;renderPage();});
filter();
</script></body></html>'''
