"""Build a self-contained dashboard from public closing data. Python 3.10+, curl."""
import json, subprocess, sys, os, traceback, re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timedelta, timezone, date
from bisect import bisect_left, bisect_right, insort

root=Path(__file__).resolve().parent
target=root/'site'/'index.html'
now=datetime.now(timezone(timedelta(hours=8)))
def fetch(url):
    opt=['--ssl-revoke-best-effort'] if os.name=='nt' else []
    return subprocess.check_output(['curl.exe' if os.name=='nt' else 'curl',*opt,'-fsSL','--retry','2','--max-time','25',url],stderr=subprocess.PIPE)

fixtures=root.parent.parent/'work'
if not (fixtures/'su.json').exists(): fixtures=root.parent
def get(name,url):
    return json.loads((fixtures/(name+'.json')).read_bytes() if '--offline' in sys.argv else fetch(url))

def fund(code):
    raw=(fixtures/(code+'.js')).read_bytes() if '--offline' in sys.argv else fetch('https://fund.eastmoney.com/pingzhongdata/'+code+'.js')
    # Extract JSON only, never run third-party scripts.
    source=raw.decode('utf-8-sig')
    if not re.search(r'\bfS_code\s*=\s*"'+code+'"',source):
        raise ValueError('Unexpected fund '+code)
    series,_=json.JSONDecoder().raw_decode(source,re.search(r'\bData_netWorthTrend\s*=\s*',source).end())
    data={}
    factor=1
    for item in series:
        d=datetime.fromtimestamp(item['x']/1000,now.tzinfo).date()
        if d<date(2024,7,30) or d>now.date(): continue
        nav=float(item['y'])
        if not 0<nav<1000 or (data and d<=prior): raise ValueError('Invalid NAV '+code)
        if data and item.get('unitMoney'):
            factor*=previous*(1+float(item['equityReturn'])/100)/nav
        data[d]=[nav,round(nav*factor,8)]
        previous,prior=nav,d
    return data

def hong_kong():
    funds=[fund(code) for code in ('020988','021633','000071')]
    dates=sorted(set.intersection(*map(set,funds)))
    if len(dates)<580 or dates[0]!=date(2024,7,30) or (now.date()-dates[-1]).days>12:
        raise ValueError('Incomplete HK history')
    if any((b-a).days>16 for a,b in zip(dates,dates[1:])):
        raise ValueError('Gap in HK history')
    return [[d.isoformat(),*(f[d][0] for f in funds),*(f[d][1] for f in funds)] for d in dates]

def rank(a,x):
    return (bisect_left(a,x)+bisect_right(a,x)+1)/(2*len(a))

def mainland():
    def quotes(code):
        data=get(code,'https://www.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat?indexCode='+code+'&startDate=2013-01-01&endDate='+str(now.date())+'&frequency=day')['data']
        if data['indexCode']!=code:raise ValueError('Unexpected index')
        return {r[0]:float(r[5]) for r in data['data'] if r[0]<=str(now.date()) and (r[0]!=str(now.date()) or now.hour>=16)}
    g,v=quotes('980080'),quotes('980081')
    val=get('su','https://guzhi.suilang.net/i/000985/data.json')
    e,y=dict(val['erp']),dict(val['bond'])
    dates=sorted(g.keys()&v.keys()&e.keys()&y.keys())
    if len(dates)<3393 or dates[0]!='2013-01-04' or set(dates)!={d for d in (g.keys()|v.keys()) if d<=dates[-1]}:
        raise ValueError('Incomplete series')
    if (now.date()-date.fromisoformat(dates[-1])).days>12:raise ValueError('Quotes outdated')
    if target.exists():
        prev=re.search(r'data-close="([0-9-]+)"',target.read_text(encoding='utf8'))
        if prev and prev[1]>dates[-1]:raise ValueError('Date regression')
    ratios=[];pe=[];erp=[];rows=[]
    for d in dates:
        date.fromisoformat(d)
        if not (0<g[d]<1e7 and 0<v[d]<1e7 and 0<e[d]+y[d]<100):raise ValueError(d)
        r=g[d]/v[d];insort(ratios,r)
        pe.append(100/(e[d]+y[d]));erp.append(e[d])
        if len(pe)<720:continue
        m=(rank(sorted(pe[-720:]),pe[-1])+1-rank(sorted(erp[-720:]),e[d]))/2
        s=rank(ratios,r)
        stock=.8-.2*m
        growth=stock*(.5-.2*s)
        rows.append([d,*[round(x,6) for x in [m*100,s*100,growth*100,(stock-growth)*100,(1-stock)*100,pe[-1],e[d],r,g[d],v[d]]]])
    return rows

def previous_build():
    if target.exists(): return target.read_text(encoding='utf8')
    if '--offline' in sys.argv: return ''
    try:
        full_name=os.getenv('GITHUB_REPOSITORY','')
        if not re.fullmatch(r'[a-zA-Z0-9-]+/[a-zA-Z0-9._-]+',full_name): return ''
        owner,repo=full_name.split('/')
        path='' if repo.lower()==owner.lower()+'.github.io' else repo+'/'
        return fetch(f'https://{owner.lower()}.github.io/{path}').decode('utf-8')
    except Exception:
        return ''

def load_market(source,label,width,loader):
    # A clean Actions runner has no local history. Only accept dated numeric rows.
    match=re.search(r'\bconst '+label+r'=(\[\[.*?\]\])',source)
    old=[]
    if match:
        try:
            data=json.loads(match[1])
            if all(len(r)==width and date.fromisoformat(r[0]).isoformat()==r[0]
                   and all(type(x) in (float,int) and abs(x)<1e10 for x in r[1:]) for r in data):
                old=data
        except (ValueError,TypeError,IndexError):
            pass
    try:
        fresh=loader()
        if old and (fresh[-1][0]<old[-1][0] or not {r[0] for r in old}.issubset({r[0] for r in fresh})):
            raise ValueError('Market history regression')
        print(label, fresh[-1])
        return fresh,''
    except Exception as exc:
        if not old: raise
        print('::warning::Using previous '+label+' data: '+str(exc))
        return old,'本次更新失败，暂用上次成功的数据。'

CODES='sh000300 sh000001 sz399006 hkHSI hkHSTECH hkHSCEI us.INX us.NDX us.IXIC hf_XAU sh518880 usGLD.AM'.split()
def bars_valid(bars,code):
    if not 310<=len(bars)<=600: return False
    for i,(d,op,close,high,low) in enumerate(bars):
        if date.fromisoformat(d).isoformat()!=d or d>now.date().isoformat(): return False
        if not all(type(x) in (int,float) and 0<x<1e7 for x in (op,close,high,low)): return False
        if low>min(op,close)+.05 or high<max(op,close)-.05: return False
        if i and (bars[i-1][0]>=d or abs(close/bars[i-1][2]-1)>.40): return False
    return code!='us.NDX' or bars[-1][2]>1000

def index_history(source):
    stored={}
    old=re.search(r'const historyData=(\{[^\n]+\})\s*;',source)
    if old:
        try: stored=json.loads(old[1])
        except ValueError: pass
    def load(code):
        try:
            previous=stored.get(code,[])
            if not bars_valid(previous,code): previous=[]
        except (ValueError,TypeError,IndexError,AttributeError): previous=[]
        try:
            if code=='hf_XAU':
                raw=(root/'data'/'sina').read_bytes() if '--offline' in sys.argv else fetch(
                    'https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20data=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU')
                day=json.JSONDecoder().raw_decode(raw.decode('utf8').split('=(',1)[1])[0]
                bars=[[r['date'],*[float(r[k]) for k in ('open','close','high','low')]] for r in day[-550:]]
            else:
                raw=(root/'data'/('k'+code)).read_bytes() if '--offline' in sys.argv else fetch(
                    'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param='+code+',day,,,550,'+('' if code in CODES[10:] else 'qfq'))
                # The nested qt field may identify a different instrument. Use only day.
                day=json.loads(raw)['data'][code]['day']
                bars=[[r[0],*map(float,r[1:5])] for r in day][-550:]
            if not bars_valid(bars,code) or (previous and previous[-1][0]>bars[-1][0]):
                raise ValueError('Unexpected daily series')
            print(code,bars[-1])
            return bars
        except Exception as exc:
            print('::warning::'+code+' snapshot unavailable: '+str(exc))
            return previous
    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(CODES,pool.map(load,CODES)))

def build():
    source=previous_build() or gzip.decompress((root/'market.gz').read_bytes()).decode('utf8')
    rows,warn=load_market(source,'rows',11,mainland)
    hk,hkwarn=load_market(source,'hkRows',7,hong_kong)
    history=index_history(source)
    def encode(data): return json.dumps(data,separators=(',',':'),allow_nan=False)
    html=(root/'template.html').read_text(encoding='utf8')
    for key,value in {'HISTORY':encode(history),'ROWS':encode(rows),'DATE':rows[-1][0],'WARN':warn,'HKROWS':encode(hk),
                      'HKDATE':hk[-1][0],'HKWARN':hkwarn,'CHECK':now.strftime('%Y-%m-%d %H:%M')}.items():
        html=html.replace('@'+key+'@',value)
    target.parent.mkdir(exist_ok=True)
    tmp=target.with_suffix('.tmp')
    tmp.write_text(html,encoding='utf8')
    tmp.replace(target)
import gzip,navfeed,shutil,briefing
def publish():
    target.parent.mkdir(exist_ok=True)
    offline='--offline' in sys.argv
    if not offline:
        try:
            build()
        except Exception:
            traceback.print_exc()
            print('::warning::Keeping the last market snapshot')
    if not target.exists():
        page=previous_build() or gzip.decompress((root/'market.gz').read_bytes()).decode('utf8')
        target.write_text(page,encoding='utf8')
    page=target.read_text(encoding='utf8')
    if 'portfolio.html#account' not in page:
        page=page.replace('<div class="tools">','<div class="tools"><a style="display:inline-flex;align-items:center;background:#62dfc6;color:#092322;font-size:13px;font-weight:700;padding:8px 10px;border-radius:9px;white-space:nowrap;text-decoration:none" href="portfolio.html#account">我的持仓 ↗</a>',1)
    if 'id="mobile6"' not in page:
        page=page.replace('</head>','<style id="mobile6">@media(max-width:600px){.mast{flex-wrap:wrap;gap:10px}.mast .tools{flex-wrap:wrap}.tools a{font-size:12px!important}.tools button{padding:6px 8px}}</style></head>')
    target.write_text(page,encoding='utf8')
    portfolio=(root/'portfolio.html').read_text(encoding='utf8')
    if offline:
        data=gzip.decompress((root/'quotes.json.gz').read_bytes()).decode('utf8')
    else:
        previous={}
        feed=navfeed.build(previous=previous)
        sample=json.JSONDecoder().raw_decode(portfolio.split('const D=',1)[1])[0]
        try:
            feed['brief']=briefing.build(page,now,navfeed.get,previous,sample['signal'][1][:7])
        except Exception:
            traceback.print_exc()
            print('::warning::Daily analysis unavailable. Publishing NAVs without market rankings.')
            feed['brief']=dict(items={},values={},complete=False)
        data=navfeed.encode(feed)
    (target.parent/'funds.json').write_text(data,encoding='utf8')
    fundpage=portfolio.replace('__FUND_NAV_DATA__',data)
    (target.parent/'portfolio.html').write_text(fundpage,encoding='utf8')
    for name in ['均衡档逐日净值.csv','长周期回测.csv','滚动收益.csv']:
        shutil.copyfile(root/name,target.parent/name)
if __name__=='__main__':publish()
