"""Build a self-contained dashboard from public closing data. Python 3.10+, curl."""
import json, subprocess, sys, os, traceback, re
from pathlib import Path
from datetime import datetime, timedelta, timezone, date
from bisect import bisect_left, bisect_right, insort

root=Path(__file__).resolve().parent
target=root/'site'/'index.html'
now=datetime.now(timezone(timedelta(hours=8)))
def get(name,url):
    if '--offline' in sys.argv:
        return json.loads((root.parent.parent/'work'/(name+'.json')).read_bytes())
    opt=['--ssl-revoke-best-effort'] if os.name=='nt' else []
    raw=subprocess.check_output(['curl.exe' if os.name=='nt' else 'curl',*opt,'-fsSL','--retry','2','--max-time','35',url],stderr=subprocess.PIPE)
    return json.loads(raw)

def rank(a,x):
    return (bisect_left(a,x)+bisect_right(a,x)+1)/(2*len(a))

def build():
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
    html=(root/'template.html').read_text(encoding='utf8').replace('@ROWS@',json.dumps(rows,separators=(',',':'),allow_nan=False)).replace('@DATE@',dates[-1]).replace('@CHECK@',now.strftime('%Y-%m-%d %H:%M'))
    target.parent.mkdir(exist_ok=True)
    tmp=target.with_suffix('.tmp')
    tmp.write_text(html,encoding='utf8')
    tmp.replace(target)
    print(rows[-1])
if __name__=='__main__':
    try:
        build()
    except Exception:
        (root/'last-error.log').write_text(str(now)+'\n'+traceback.format_exc(),encoding='utf8')
        raise
    else:
        (root/'last-error.log').unlink(missing_ok=True)
