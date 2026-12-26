"""Public fund quotes. Bulk feeds and a fixed watch list only. No user data or remote script execution."""
from pathlib import Path
from datetime import date,datetime,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
import json,re,os,gzip,subprocess,math
HERE=Path(__file__).resolve().parent
TZ=timezone(timedelta(hours=8))
CORE='020988 021633 021000 000071 159941 513100 513500 159259 159263 518880 070009 520570 159750 513660 050025 270042 006479 040046 000834 513180 159740 020989 021634'.split()
def get(url):
 opt=['--ssl-revoke-best-effort'] if os.name=='nt' else []
 return subprocess.check_output(['curl.exe' if os.name=='nt' else 'curl',*opt,'-fsSL','--connect-timeout','8','--max-time','28','--retry','1','-A','Mozilla/5.0','-e','https://fund.eastmoney.com/data/fundranking.html' if 'eastmoney.com' in url else '',url],stderr=subprocess.PIPE)
def value(s,pattern):
 return json.JSONDecoder().raw_decode(s,re.search(pattern,s).end())[0]
def encode(o):
 return json.dumps(o,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
def build(seed=False,offline=False,previous=None):
 now=datetime.now(TZ)
 today=now.date()
 def validcode(k):return isinstance(k,str) and re.fullmatch('[0-9]{6}',k)
 rows={}
 received=set()
 def offer(code,name,kind,day=None,price=None,rate=None):
  if not validcode(code):return
  if code not in rows:rows[code]=[str(name)[:90],str(kind)[:50],None,None,None]
  row=rows[code]
  if not row[0] and name:row[0]=str(name)[:90]
  if not row[1] and kind:row[1]=str(kind)[:50]
  if not day or not price or not re.fullmatch(r'\d{4}-\d\d-\d\d',day):return
  try:
   if date.fromisoformat(day)>today or day<(row[2] or ''):return
   n=float(price)
   if not 0<n<10000:return
   try:x=float(str(rate).strip('%'))
   except:x=None
   rate=x if x is not None and math.isfinite(x) and abs(x)<150 else None
   if rate is None and day==row[2] and n==row[3]:rate=row[4]
   row[2:]=[day,n,rate]
   received.add(code)
  except (TypeError,ValueError):pass
 def restore(o):
  for c,r in o['items'].items():
   if len(r)==5:offer(c,*r)
 base=HERE/'quotes.json.gz'
 if base.exists() and not seed:restore(json.loads(gzip.decompress(base.read_bytes())))
 repo=os.getenv('GITHUB_REPOSITORY','')
 if re.fullmatch('[A-Za-z0-9-]+/[A-Za-z0-9_.-]+',repo) and not offline:
  owner,project=repo.split('/')
  try:
   prior=json.loads(get('https://'+owner.lower()+'.github.io/'+project+'/funds.json'))
   restore(prior)
   if previous is not None and isinstance(prior.get('brief'),dict):previous.update(prior['brief'])
  except Exception:print('::warning::Previous fund bundle unavailable')
 src={
 'list':'https://fund.eastmoney.com/js/fundcode_search.js',
 'all.txt':'https://fund.eastmoney.com/Data/Fund_JJJZ_Data.aspx?t=1&lx=1&letter=&gsid=&text=&sort=zdf,desc&page=1,50000&dt=&atfc=&onlySale=0',
 'rank':f'https://fund.eastmoney.com/data/rankhandler.aspx?op=ph&dt=kf&ft=all&rs=&gs=0&sc=rzdf&st=desc&sd={today-timedelta(days=365)}&ed={today}&qdii=&tabSubtype=,,,,,&pi=1&pn=50000&dx=1&v=0.5832',
 'etf':'https://fund.eastmoney.com/cnjy_dwjz.html'}
 src.update({c:'https://fund.eastmoney.com/pingzhongdata/'+c+'.js' for c in CORE})
 def download(k):
  try:
   f=HERE/'fixture'/k
   if offline or seed and f.exists():return f.read_bytes()
   if seed:
    f.parent.mkdir(exist_ok=True);b=get(src[k]);f.write_bytes(b);return b
   return get(src[k])
  except Exception:return None
 received.clear()
 success=[]
 bulk=False
 with ThreadPoolExecutor(5) as ex:
  for k,b in zip(src,ex.map(download,src)):
   if not b:continue
   try:
    s=b.decode('gb18030' if k=='etf' else 'utf-8-sig',errors='replace')
    if k=='list':
     for x in value(s,r'var r\s*=\s*'):
      if validcode(x[0]):offer(x[0],x[2],x[3]);rows[x[0]][:2]=[x[2][:90],x[3][:50]]
    elif k=='all.txt':
     ds=value(s,r'showday:\s*')
     for a in value(s,r'datas:\s*'):
      offer(a[0],a[1],'',ds[1],a[5]);offer(a[0],a[1],'',ds[0],a[3],a[8])
    elif k=='rank':
     for line in value(s,r'datas:\s*'):
      a=line.split(',')
      if len(a)>=7:offer(a[0],a[1],'',a[3],a[4],a[6])
    elif k=='etf':
     ds=re.findall(r'<nobr>(\d{4}-\d\d-\d\d)</nobr>',s)
     for code,body in re.findall(r'id="tr(\d{6})">(.*?)</tr>',s,re.S):
      f=[re.sub('<[^>]+>','',v).strip() for v in re.findall(r'<td[^>]*>(.*?)</td>',body,re.S)]
      if len(f)==14 and code==f[3]:
       offer(code,'',f[5],ds[1],f[8]);offer(code,'',f[5],ds[0],f[6],f[11])
    else:
     if not re.search(r'fS_code\s*=\s*"'+k+'"',s):continue
     x=value(s,r'\bData_netWorthTrend\s*=\s*')[-1]
     name=value(s,r'fS_name\s*=\s*')
     offer(k,name,'',datetime.fromtimestamp(x['x']/1000,TZ).date().isoformat(),x['y'],x.get('equityReturn'))
    if k in ('all.txt','rank') and len(received)>=10000:bulk=True
    success.append(k)
   except Exception as err:print('::warning::'+k+' parse failed '+type(err).__name__)
 priced=sum(r[3] is not None for r in rows.values())
 if priced<15000:raise ValueError('Insufficient public NAV coverage')
 if not bulk:print('::warning::Bulk feeds unavailable; keeping dated values')
 result=dict(items=rows,checked=now.strftime('%Y-%m-%d %H:%M'),priced=priced,bulk=bulk,received=len(received))
 if seed:base.write_bytes(gzip.compress(encode(result).encode()))
 print('NAVs',priced,'with dates,',len(success),'sources',[(k,rows[k][2:4]) for k in CORE[:7]])
 return result
if __name__=='__main__':build(seed=True)
