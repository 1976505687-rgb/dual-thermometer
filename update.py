"""Build a self-contained dashboard from public closing data. Python 3.10+, curl."""
import json, subprocess, sys, os, traceback, re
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
        return fetch('https://1976505687-rgb.github.io/dual-thermometer/').decode('utf-8')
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

def build():
    source=previous_build()
    rows,warn=load_market(source,'rows',11,mainland)
    hk,hkwarn=load_market(source,'hkRows',7,hong_kong)
    def encode(data): return json.dumps(data,separators=(',',':'),allow_nan=False)
    html=(root/'template.html').read_text(encoding='utf8')
    for key,value in {'ROWS':encode(rows),'DATE':rows[-1][0],'WARN':warn,'HKROWS':encode(hk),
                      'HKDATE':hk[-1][0],'HKWARN':hkwarn,'CHECK':now.strftime('%Y-%m-%d %H:%M')}.items():
        html=html.replace('@'+key+'@',value)
    target.parent.mkdir(exist_ok=True)
    tmp=target.with_suffix('.tmp')
    tmp.write_text(html,encoding='utf8')
    tmp.replace(target)
if __name__=='__main__':
    try:
        build()
    except Exception:
        (root/'last-error.log').write_text(str(now)+'\n'+traceback.format_exc(),encoding='utf8')
        raise
    else:
        (root/'last-error.log').unlink(missing_ok=True)
