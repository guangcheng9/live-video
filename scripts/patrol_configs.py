"""Generate TVBox configurations from structurally accepted single-config snapshots."""
from copy import deepcopy
from html import escape
import json
from pathlib import Path

from catalog_client import _site_identity
from verified_catalog import digest
from verified_subscriptions import public_address, write_json


def merge(box, configs, *, plugins=False):
    value = deepcopy(box)
    seen = set()
    keys = set()
    names = set()
    sites = []
    def signature(site, parent):
        if str(site.get('type')) in ('0', '1', '4') and public_address(site.get('api')):
            return _site_identity(site)
        return ('plugin', digest([site.get('type'), site.get('api'), site.get('ext'),
                                  site.get('jar') or parent.get('spider'), site.get('key')]))
    for source, parent in [(None, box), *configs]:
        for original in parent['sites']:
            site = dict(original)
            ident = signature(site, parent)
            if ident in seen or (source and ident[0] == 'plugin' and not plugins):
                continue
            if source:
                if ident[0] == 'plugin' and not site.get('jar') and parent.get('spider'):
                    site['jar'] = parent['spider']
                key = 'site_' + digest(ident)[:20]
                site['key'] = key
                name = str(site.get('name') or original.get('key'))
                site['name'] = name if name not in names else name + ' · ' + source['name']
            while site['key'] in keys:
                site['key'] += '_2'
            seen.add(ident)
            names.add(site.get('name'))
            keys.add(site['key'])
            sites.append(site)
    value['sites'] = sites
    return value


def render(access, summary, base):
    def entry(label, url, note):
        return ('<div class="entry"><div><strong>' + escape(label) + '</strong><small>' + escape(note) +
                '</small></div><a href="' + escape(url) + '">' + escape(url) + '</a>'
                '<button type="button" aria-label="复制' + escape(label) + '地址">复制地址</button></div>')
    entries = ''.join(entry(c['name'], c['url'], str(c['sites']) + ' 个站点') for c in access['configurations'])
    primary = ''.join([
        entry('推荐单仓', base+'box.json', f"{access['sites']} 个站点，保留 X4 环境，合并兼容接口"),
        entry('稳定直播', base+'live.m3u', f"{summary['channel_count']} 个频道名，{summary['line_count']} 条线路"),
        entry('全站单仓', base+'all-sites.json', f"{access['all_sites']} 个站点，含第三方插件，部分需独立配置"),
        entry('多仓目录', base+'depot.json', '仅限支持 urls 的客户端，夜神请使用单仓')])
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,"><title>TVBox 订阅与单仓目录</title><style>
*{box-sizing:border-box}body{margin:0;background:#f5f7f4;color:#213b31;font:16px/1.6 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1240px;padding:36px 24px 80px;margin:auto}h1,h2{line-height:1.3;margin:0 0 12px}h1{font-size:30px}h2{font-size:23px;margin-top:38px}
a{color:#18573d;text-underline-offset:4px;overflow-wrap:anywhere}p,small{color:#52665c}small{display:block;font-size:14px}header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}
.entry{display:grid;grid-template-columns:minmax(260px,2fr) minmax(0,3fr) auto;align-items:center;gap:20px;background:white;padding:16px 20px;border-bottom:1px solid #d6e0d8;overflow-wrap:anywhere}.entry a{font:14px/1.6 monospace}.entry[hidden]{display:none}
button,input{font:inherit;border:1px solid #a1b7a9;border-radius:6px;padding:9px 14px;background:white;color:#18573d}button{cursor:pointer;min-width:102px}button:hover,.entry:first-child button{background:#18573d;color:white}button:active{background:#103f2e}input{width:min(100%,430px);margin-bottom:12px} :focus-visible{outline:3px solid #488461;outline-offset:3px}#feedback{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#173e2e;color:white;border-radius:6px}#feedback:not(:empty){padding:10px 16px}
@media(max-width:800px){main{padding:26px 20px}h1{font-size:25px}.entry{grid-template-columns:minmax(0,1fr) auto;padding:14px;gap:10px}.entry a{grid-column:1/-1;grid-row:2}button{font-size:14px;min-width:88px;padding:10px}}
</style><main><header><h1>TVBox 订阅地址</h1><a href="#configs">查找独立单仓 ↓</a></header>
<p>在 TVBox 设置中粘贴单仓地址，回到首页切换数据源。单仓已附带稳定直播，无需重复配置。</p><section>''' + primary + '''</section>
<p>每两小时分批巡检。间隔至少 30 分钟，连续两次通过后加入，连续三次明确失败后移除。每个频道名最多保留三条线路。<a href="patrol.json">查看本轮结果</a></p>
<h2 id="configs">独立单仓目录 · ''' + str(len(access['configurations'])) + ''' 份</h2>
<p>单仓数量按配置统计，站点数量按入口统计。插件、解析规则和播放能力因客户端而异。若全站单仓里的站点无法使用，可复制它所属的独立单仓地址。只导入你信任的第三方配置。</p>
<input type="search" aria-label="搜索单仓或站点" placeholder="搜索单仓或站点名称"><span id="count" role="status"></span><div id="list">''' + entries + '''</div>
<p><a href="client-access.json">下载单仓索引</a> · <a href="audit.html">查看来源审计</a></p><div id="feedback" role="status"></div></main>
<script>const sites=''' + json.dumps([c['names'] for c in access['configurations']], ensure_ascii=False).replace('<',r'\u003c') + ''';
let timer;document.addEventListener('click',async e=>{if(!e.target.matches('button'))return;const a=e.target.parentElement.querySelector('a'),msg=document.querySelector('#feedback');try{await navigator.clipboard.writeText(a.href);msg.textContent='地址已复制'}catch{const range=document.createRange();range.selectNodeContents(a);const sel=window.getSelection();sel.removeAllRanges();sel.addRange(range);msg.textContent='地址已选中，请手动复制'}clearTimeout(timer);timer=setTimeout(()=>msg.textContent='',2600)});
document.querySelector('input').oninput=e=>{let n=0;const q=e.target.value.trim().toLowerCase();document.querySelectorAll('#list .entry').forEach((row,i)=>{row.hidden=!(row.innerText+' '+row.querySelector('strong').textContent+' '+sites[i].join(' ')).toLowerCase().includes(q);if(!row.hidden)n++});document.querySelector('#count').textContent=' 匹配 '+n+' 份单仓'};</script></html>'''


def configure(stage: Path, output: Path, base, summary):
    read = lambda name: json.loads((stage / name).read_bytes())
    access = read('client-access.json')
    lives = [{'type': 0, 'name': '稳定直播', 'url': base + 'live.m3u'}]
    configs, entries = [], []
    for c in access['configurations']:
        if c['scope'] != 'configuration_structure_only' or not c['url'].startswith(base+'configs/'):
            continue
        name = c['url'][len(base):]
        (stage/name).resolve().relative_to((stage/'configs').resolve())
        cfg = read(name)
        cfg.pop('urls', None)
        cfg['lives'] = lives
        write_json(output/name, cfg)
        c['names'] = [str(site.get('name') or site['key']) for site in cfg['sites']]
        configs.append((c, cfg))
        entries.append({'name': c['name'], 'url': c['url']})
    if not configs:
        raise ValueError('missing independent configurations')
    box = read('client-box.json')
    box.pop('urls', None)
    box['lives'] = lives
    standard = merge(box, configs)
    full = merge(standard, configs, plugins=True)
    for filename in ('client-box.json','box.json','vod.json'):
        write_json(output/filename, standard)
    write_json(output/'all-sites.json', full)
    write_json(output/'automatic-vod.json', read('automatic-vod.json'))
    write_json(output/'automatic-box.json', dict(read('automatic-vod.json'), lives=lives))
    write_json(output/'aggregator-live.json', dict(sites=[], lives=lives))
    write_json(output/'aggregator-depot.json', {'urls': entries})
    write_json(output/'depot.json', {'urls': entries + ([{'name':'自动获取','url':base+'automatic-box.json'}]
                                                       if read('automatic-vod.json')['sites'] else [])})
    access.update(mode='merged', config_url=base+'box.json', live_playlist=base+'live.m3u',
                  all_sites_url=base+'all-sites.json', sites=len(standard['sites']), all_sites=len(full['sites']),
                  configurations=[c for c,_ in configs], scope='单仓按配置结构收录。全站单仓保留站点插件引用，不能保证兼容所有独立插件环境。')
    write_json(output/'client-access.json', access)
    (output/'index.html').write_text(render(access, summary, base), encoding='utf8')
    return access
