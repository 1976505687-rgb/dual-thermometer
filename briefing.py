"""Daily observations for the brief. Historical backtests are never rewritten."""
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from statistics import fmean, stdev

# Stable keys used by portfolio.html. H/K/T are RMB fund proxies, not HKD indices.
MODEL = 'GVHKTQSD'
WATCH = 'BHXQSDGVKT'
US = {'Q': 'QQQ', 'S': 'SPY', 'D': 'GLD'}


def series(rows, today, minimum=241):
    out = {}
    for day, v in rows:
        if date.fromisoformat(day).isoformat() != day or day > today.isoformat():
            raise ValueError('bad quote date')
        if not (type(v) in (int, float) and 0 < v < 1e8):
            raise ValueError('bad close')
        if day in out and v != out[day]:
            raise ValueError('conflicting prices')
        out[day] = v
    ordered = dict(sorted(out.items()))
    if len(ordered) < minimum:
        raise ValueError('insufficient history')
    tail = list(ordered.items())[-241:]
    for (a, x), (b, y) in zip(tail, tail[1:]):
        if (date.fromisoformat(b)-date.fromisoformat(a)).days > 18 or abs(y/x-1) > .4:
            raise ValueError('gap or implausible close')
    return ordered


def measures(prices):
    p = list(prices.values())
    ret = [b/a-1 for a, b in zip(p[-61:], p[-60:])]
    pct = lambda v: round(v*100, 5)
    return dict(date=next(reversed(prices)), day=pct(p[-1]/p[-2]-1),
                r20=pct(p[-1]/p[-21]-1), r120=pct(p[-1]/p[-121]-1),
                high=pct(p[-1]/max(p[-240:])-1), trend=pct(p[-1]/fmean(p[-200:])-1),
                vol=pct(stdev(ret)*math.sqrt(240)))


def yahoo(raw, symbol, today):
    item = json.loads(raw)['chart']['result'][0]
    meta = item['meta']
    if meta['symbol'] != symbol or meta['currency'] != ('CNY' if symbol == 'CNY=X' else 'USD'):
        raise ValueError('wrong instrument')
    times = item['timestamp']
    prices = item['indicators']['adjclose'][0]['adjclose']
    # Actions runs at 09:15 and 22:15 in Beijing. Never use today's US intraday bar.
    def rows():
        for stamp, px in zip(times, prices, strict=True):
            d = datetime.fromtimestamp(stamp, timezone.utc).date()
            if px is not None and d < today and d.weekday() < 5:
                yield d.isoformat(), px
    return series(rows(), today)


def h10(raw):
    months = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()
    rows = re.findall(r'>\s*(\d{1,2})-([A-Z]{3})-(\d{2})\s*</th>\s*<td[^>]*>\s*([\d.]+)', raw.decode('utf8'))
    data = {date(2000+int(y), months.index(m)+1, int(d)).isoformat(): float(v)
            for d, m, y, v in rows if 15 <= int(y) < 70 and 2 < float(v) < 20}
    if len(data) < 500:
        raise ValueError('H.10 missing')
    return data


def convert(prices, fx, today):
    # Use the last observed rate, never a later rate.
    rates = iter(sorted(fx.items()))
    pair = next(rates, None)
    last = None
    out = []
    for day, px in prices.items():
        while pair and pair[0] <= day:
            last = pair
            pair = next(rates, None)
        if not last or (date.fromisoformat(day)-date.fromisoformat(last[0])).days > 7:
            continue
        if not 2 < last[1] < 20:
            raise ValueError('bad exchange rate')
        out.append((day, px*last[1]))
    if not out or out[-1][0] != max(prices) or (date.fromisoformat(max(prices))-date.fromisoformat(last[0])).days > 3:
        raise ValueError('exchange rate missing')
    return series(out, today)


def month_info(today):
    first = today.replace(day=1)
    check = first
    count = 0
    while count < 4:
        if check.weekday() < 5:
            count += 1
        if count != 4:
            check += timedelta(days=1)
    end = first-timedelta(days=1)
    if today < check:
        end = end.replace(day=1)-timedelta(days=1)
    return end, check


def trend_signal(data, today):
    end, _ = month_info(today)
    months = []
    for _ in range(10):
        months.append(end)
        end = end.replace(day=1)-timedelta(days=1)
    cut = months[0].isoformat()[:7]
    ratios, closes = [], []
    for key in MODEL:
        prices = data[key]
        if max(prices)[:7] <= cut:
            raise ValueError('no following month quotes: '+key)
        last = {d[:7]: d for d in sorted(prices)}
        dates = [last[m.isoformat()[:7]] for m in months]
        if any((m-date.fromisoformat(d)).days > 7 for d, m in zip(dates, months)):
            raise ValueError('incomplete month: '+key)
        ratios.append(round(prices[dates[0]] / fmean(prices[d] for d in dates), 10))
        closes.append(dates[0])
    return dict(month=cut, dates=closes, ratios=ratios)


def previous_row(row, today):
    try:
        if date.fromisoformat(row['date']) > today:
            return None
        clean = {'date':date.fromisoformat(row['date']).isoformat(), 'saved':True}
        for k in ('day','r20','r120','high','trend','vol'):
            if type(row[k]) not in (int,float) or not abs(row[k]) < 100000:
                return None
            clean[k] = row[k]
        return clean
    except (KeyError, ValueError, TypeError):
        return None


VALUATIONS = {'B':'000300','A':'000985','H':'HSI','X':'HSTECH','Q':'NDX','S':'SP500'}
BENCHMARKS = {'Q':'^NDX','S':'^GSPC'}


def valuation(raw, code, cutoff, index=None, keep=None, anchors=None):
    o = json.loads(raw)
    if o['code'] != code:
        raise ValueError('wrong valuation series')
    y = dict(o['bond'])
    pe = {d:100/(v+y[d]) for d,v in sorted(o['erp']) if d <= cutoff and d in y
          and date.fromisoformat(d).isoformat() == d and 0.1 < v+y[d] < 100}
    source = pe
    anchor = None
    if index is not None:
        # Weekly earnings are carried between changes. Quote currency is USD.
        daily = {}
        for day, close in index.items():
            if day > cutoff:
                break
            if day in pe and (not anchor or round(pe[day],2) != round(pe[anchor],2)):
                anchor = day
            if anchor and (date.fromisoformat(day)-date.fromisoformat(anchor)).days <= 31:
                daily[day] = pe[anchor]*close/index[anchor]
                if anchors is not None:
                    anchors[day] = anchor
        pe = daily
    values = list(pe.values())[-720:]
    if len(values) < 720:
        raise ValueError('not enough valuations')
    value = values[-1]
    if keep is not None:
        keep[code] = (pe, source)
    rank = percentile(values)
    return dict(date=max(pe), pe=round(value,4), rank=round(rank,3), anchor=anchor)


def percentile(values):
    value = values[-1]
    return (sum(x < value for x in values)+sum(x <= value for x in values)+1)*50/len(values)


def new_event(data, multiples, month_end):
    # The model sees the prior month's valuation, never the current month's valuation.
    month = str(month_end)[:7]
    valuation_end = month_end.replace(day=1)-timedelta(days=1)
    start = str(valuation_end.year-10)+str(valuation_end)[4:]
    ranks, hot = {}, {}
    for k in 'AHXQS':
        full, unadjusted = multiples[k]
        history = [(d, v) for d, v in full.items() if start < d <= str(valuation_end)]
        raw = [(d, v) for d, v in unadjusted.items() if d <= str(valuation_end)]
        for rows in (history, raw):
            if len(rows) < 720 or (valuation_end-date.fromisoformat(rows[-1][0])).days > 31:
                raise ValueError('incomplete valuation '+k)
        ranks[k] = round(percentile([v for _,v in history]), 8)
        hot[k] = percentile([v for _,v in raw[-720:]]) > 90
    ranks['D'], hot['D'] = 50, False
    event = dict(month=month, valuation=str(valuation_end)[:7],
                 pe=[ranks[k] for k in 'AAHXXQSD'], hot=[hot[k] for k in 'AAHXXQSD'],
                 vol=[], ma=[[] for _ in range(15)])
    for k in MODEL:
        prices = data[k]
        if max(prices)[:7] <= month:
            raise ValueError('missing next month '+k)
        ordered = [d for d in prices if d[:7] <= month]
        if len(ordered) < 241:
            raise ValueError('short price history')
        p = [prices[d] for d in ordered[-241:]]
        returns = [b/a-1 for a,b in zip(p,p[1:])]
        event['vol'].append(round(stdev(returns)/stdev(returns[-60:]),10))
        by_month = {d[:7]:d for d in ordered}
        end, closes = month_end, []
        for n in range(1,19):
            day = by_month[str(end)[:7]]
            if (end-date.fromisoformat(day)).days > 7:
                raise ValueError('incomplete closing dates '+k)
            closes.append(prices[day])
            if n >= 4:
                event['ma'][n-4].append(round(closes[0]/fmean(closes),10))
            end = end.replace(day=1)-timedelta(days=1)
    return event


def valid_event(evt, month):
    def vector(v, limit):
        return isinstance(v,list) and len(v)==8 and all(type(z) in (int,float) and 0<=z<=limit for z in v)
    try:
        prev = str(date.fromisoformat(month+'-01')-timedelta(days=1))[:7]
        return (isinstance(evt,dict) and evt['month']==month and evt['valuation']==prev
                and vector(evt['pe'],100) and vector(evt['vol'],100) and min(evt['vol'])>0
                and len(evt['ma'])==15 and all(vector(v,20) and min(v)>0 for v in evt['ma'])
                and len(evt['hot'])==8 and all(type(x) is bool for x in evt['hot']))
    except (ValueError,TypeError,KeyError):
        return False


def event_chain(previous, data, multiples, today, base):
    # Preserve previously published inputs, including those needed by custom strategies.
    end = month_info(today)[0]
    history = previous.get('events')
    if not isinstance(history, list):
        history = []
    series = []
    pending = []
    while str(end)[:7] > base:
        pending.append(end)
        end = end.replace(day=1)-timedelta(days=1)
    for end in reversed(pending):
        month = str(end)[:7]
        saved = next((x for x in history if valid_event(x, month)), None)
        if saved is not None:
            event = {k:saved[k] for k in ('month','valuation','ma','pe','vol','hot')}
        else:
            try:
                event = new_event(data, multiples, end)
            except (KeyError,ValueError,IndexError,ArithmeticError) as exc:
                print('::warning::Dynamic inputs unavailable for',month,str(exc))
                break
        if not valid_event(event,month):
            break
        series.append(event)
    return series



# Use index closes here. The account model continues to use RMB fund returns.
INDEX_CODES = {'B':'sh000300', 'O':'sh000001', 'H':'hkHSI', 'E':'hkHSCEI', 'S':'us.INX', 'Q':'us.NDX'}
INDEX_PE = {**VALUATIONS, 'O':'000001', 'E':'HSCEI'}


SECONDARY = {'O':'000001.SS', 'H':'^HSI', 'E':'^HSCE', 'S':'^GSPC', 'Q':'^NDX'}


# Fixed RMB examples, independent of the visitor's local account.
FUND_CODES = {'B':'460300','O':'100053','H':'000071','E':'110031','S':'050025','Q':'016452'}


def fund_terms(blob, today):
    """Parse public subscription status as data. Do not reuse yesterday's limits on error."""
    result = {}
    try:
        text = blob.decode('utf-8-sig')
        def read_array(key):
            pos = re.search(r'\b'+key+r':\s*',text).end()
            return json.JSONDecoder().raw_decode(text,pos)[0]
        days = [date.fromisoformat(d) for d in read_array('showday')]
        if len(days)!=2 or not days[1] < days[0] <= today or (today-days[0]).days > 4:
            raise ValueError('old or invalid status dates')
        seen = set()
        for a in read_array('datas'):
            if not isinstance(a,list) or len(a)!=13 or a[0] not in FUND_CODES.values():
                continue
            code = a[0]
            if code in seen:
                result.pop(code,None)
                continue
            seen.add(code)
            try:
                nav_day = next(d for d in days if d.strftime('%m-%d') == a[4])
                if (today-nav_day).days > 4 or not 0 < float(a[3]) < 10000:
                    continue
                row = dict(name=a[1], date=str(nav_day), nav=float(a[3]), asof=str(days[0]))
                if a[5] == '暂停申购':
                    row['state'] = 'paused'
                elif a[5] in ('开放申购','限大额') and a[11]=='1' and a[6]=='开放赎回':
                    start, limit = float(a[8]),float(a[9])
                    if not 0 < start <= limit <= 1e12 or (a[5]=='限大额' and limit>=1e10):
                        continue
                    row.update(state='limited' if a[5]=='限大额' else 'open',
                               minimum=start, maximum=limit)
                else:
                    continue
                result[code] = row
            except (TypeError,StopIteration,ValueError,ArithmeticError):
                continue
    except (TypeError,ValueError,AttributeError,IndexError):
        print('::warning::Cannot validate subscription limits')
        return {}
    print('Fund purchase checks:', {k:r['state'] for k,r in result.items()})
    return result



def check_prices(key, raw, now):
    """Second feed uses index prices, never a fund NAV or currency conversion."""
    if key == 'B':
        rows = [(r['day'],float(r['close'])) for r in json.loads(raw['checkB'])]
    else:
        blob = raw[('usd' if key in BENCHMARKS else 'check')+key]
        response = json.loads(blob)['chart']['result'][0]
        meta = response['meta']
        currency = 'USD' if key in 'SQ' else 'HKD' if key in 'HE' else 'CNY'
        if meta['symbol'] != SECONDARY[key] or meta['currency'] != currency:
            raise ValueError('wrong reference series')
        px = response['indicators']['quote'][0]['close']
        rows = [(datetime.fromtimestamp(t,timezone.utc).date().isoformat(),c)
                for t,c in zip(response['timestamp'],px,strict=True) if c is not None]
    today = now.date()
    allow_today = key not in 'SQ' and now.hour >= (17 if key in 'HE' else 16)
    return series(((d,v) for d,v in rows if d<str(today) or (d==str(today) and allow_today)),today)


def past_signals(closes, multiples, anchors=None):
    """Check the first qualifying close, enter at the NEXT close, never overlap periods."""
    from bisect import bisect_right
    pe_days = sorted(multiples)
    pe = [multiples[d] for d in pe_days]
    days = sorted(closes)
    prices = [closes[d] for d in days]
    breaks = [0]
    for i in range(1,len(days)):
        missing = (date.fromisoformat(days[i])-date.fromisoformat(days[i-1])).days > 18
        breaks.append(breaks[-1] + int(missing or abs(prices[i]/prices[i-1]-1) > .4))
    # Require both a full price window and 720 already available PE observations.
    first = None
    signals = []
    for j in range(239, len(days)):
        day = days[j]
        n = bisect_right(pe_days,day)
        if n < 720 or pe_days[n-1] != day or breaks[j] != breaks[j-239]:
            continue
        if anchors is not None and (day not in anchors or
                (date.fromisoformat(day)-date.fromisoformat(anchors[day])).days > 14):
            continue
        if first is None:
            first = day
        if prices[j] <= .90*max(prices[j-239:j+1]) and percentile(pe[n-720:n]) < 25:
            signals.append(j)
    result = {'from':first,'to':days[-1]}
    for horizon in (240,1200):
        samples = []
        next_free = 0
        for j in signals:
            start = j+1
            end = start+horizon
            if j < next_free or end >= len(prices):
                continue
            if breaks[j] != breaks[end]:
                continue
            samples.append([days[j],days[start],days[end],
                            round((prices[end]/prices[start]-1)*100,2),
                            round((min(prices[start:end+1])/prices[start]-1)*100,2)])
            next_free = end+1
        result[str(horizon)] = samples
    return result


def check_index(key, raw, now, row, multiples, anchors):
    reference = check_prices(key,raw,now)
    day = max(reference)
    last = reference[day]
    peak = max(list(reference.values())[-240:])
    row['check'] = dict(source='sina' if key=='B' else 'yahoo', date=day,
                        close=round(last,5), peak=round(peak,5))
    if day != row['date'] or abs(last/row['close']-1)>.0005 or abs(peak/row['peak']-1)>.0005:
        return
    row['history'] = past_signals(reference,multiples,anchors)



def broad_indices(history, raw, now):
    output = {}
    today = now.date()
    for k, symbol in INDEX_CODES.items():
        # Do not mix an intraday value with previous closes.
        def finished(d):
            return d < str(today) or (d == str(today) and k not in 'SQ'
                                       and now.hour >= (17 if k in 'HE' else 16))
        try:
            prices = series(((d,c) for d,_,c,_,_ in history[symbol] if finished(d)),today)
            last = max(prices)
            tail = list(prices.items())[-240:]
            peak_date, peak = max(tail, key=lambda item: item[1])
            row = output[k] = dict(date=last, close=prices[last], peak=peak, peakDate=peak_date,
                                    day=round(100*(prices[last]/tail[-2][1]-1),5),
                                    r20=round(100*(prices[last]/tail[-21][1]-1),5),
                                    line=[p for _,p in tail])
            idx = None
            if k in BENCHMARKS:
                idx = yahoo(raw['usd'+k], BENCHMARKS[k], today)
                if last not in idx or abs(idx[last]/prices[last]-1) > .002:
                    raise ValueError('index sources disagree')
            valuation_history = {}
            anchors = {} if idx is not None else None
            estimates = valuation(raw['val'+k], INDEX_PE[k], last, idx, valuation_history, anchors)
            if estimates['date'] == last:
                row['valuation'] = estimates
                check_index(k, raw, now, row, valuation_history[INDEX_PE[k]][0], anchors)
        except (TypeError, KeyError, ValueError, IndexError, AttributeError, ArithmeticError) as exc:
            print('::warning::Index observation unavailable', symbol, type(exc).__name__)
    print('Indices:', {k:(v['date'],v.get('valuation',{}).get('rank')) for k,v in output.items()})
    return output




def build(page, now, get, previous=None, base="2026-11"):
    today = now.date()
    previous = previous if isinstance(previous, dict) else {}
    def extract(key):
        try:
            return json.JSONDecoder().raw_decode(page.split('const '+key+'=',1)[1])[0]
        except (IndexError, ValueError):
            return {}
    data = {}
    def accept(key, load):
        try:
            values = load()
            data[key] = series(values, today)
        except Exception as exc:
            print('::warning::Daily series', key, type(exc).__name__)

    history = extract('historyData')
    for key, symbol in [('B','sh000300'),('X','hkHSTECH')]:
        accept(key, lambda: ((d, c) for d, _, c, _, _ in history[symbol]
                            if d < today.isoformat() or (d == today.isoformat() and now.hour >= 17)))
    hk = extract('hkRows')
    for key, col in [('H',6),('K',4),('T',5)]:
        accept(key, lambda: ((r[0], r[col]) for r in hk if r[0] < today.isoformat() or now.hour >= 17))

    urls = {k: 'https://www.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat?indexCode='+code+
            '&startDate='+str(today-timedelta(days=1400))+'&endDate='+str(today)+'&frequency=day'
            for k, code in [('G','480080'),('V','480081')]}
    for k, ticker in {**US, 'fx':'CNY=X'}.items():
        urls[k] = 'https://query1.finance.yahoo.com/v8/finance/chart/'+ticker+'?interval=1d&range=5y'
    for k, code in INDEX_PE.items():
        urls['val'+k] = 'https://guzhi.suilang.net/i/'+code+'/data.json'
    end_ts = int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp())
    for k, ticker in BENCHMARKS.items():
        urls['usd'+k] = 'https://query1.finance.yahoo.com/v8/finance/chart/'+ticker+'?interval=1d&period1=1451606400&period2='+str(end_ts)
    urls['dealing'] = ('https://fund.eastmoney.com/Data/Fund_JJJZ_Data.aspx?'
                       't=8&page=1,50000&js=reData&sort=fcode,asc')
    urls['checkB'] = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                      'CN_MarketData.getKLineData?symbol=sh000300&scale=240&ma=no&datalen=5000')
    for k in 'OHE':
        urls['check'+k] = ('https://query1.finance.yahoo.com/v8/finance/chart/'+SECONDARY[k]+
                           '?interval=1d&period1=1262304000&period2='+str(end_ts))
    urls['fed'] = 'https://www.federalreserve.gov/releases/h10/hist/dat00_ch.htm'
    def download(k):
        try:
            if urls[k].startswith('https://query1.finance.yahoo.com/'):
                try:
                    response = get(urls[k])
                    symbol = urls[k].split('/')[-1].split('?')[0]
                    if k.startswith('check'):
                        check_prices(k[-1],{k:response},now)
                    else:
                        yahoo(response, symbol, today)
                    return response
                except Exception:
                    return get(urls[k].replace('query1.finance.yahoo.com','query2.finance.yahoo.com'))
            return get(urls[k])
        except Exception as exc:
            print('::warning::Daily source', k, type(exc).__name__)
            return b''
    with ThreadPoolExecutor(5) as pool:
        raw = dict(zip(urls, pool.map(download, urls)))

    def cn(k, code):
        item = json.loads(raw[k])['data']
        if item['indexCode'] != code:
            raise ValueError('wrong index')
        return [(r[0], float(r[5])) for r in item['data'] if r[0] < today.isoformat()
                or (r[0] == today.isoformat() and now.hour >= 16)]
    for k, code in [('G','480080'),('V','480081')]:
        accept(k, lambda: cn(k,code))

    result = dict(checked=now.strftime('%Y-%m-%d %H:%M'), items={}, indices=broad_indices(history,raw,now),
                  funds=fund_terms(raw['dealing'],today))
    try:
        fx = h10(raw['fed'])
        if max(fx) >= str(today) or (today-date.fromisoformat(max(fx))).days > 18:
            raise ValueError('H.10 outdated')
        result['official'] = max(fx)
        if raw['fx']:
            try:
                recent = yahoo(raw['fx'], 'CNY=X', today)
                fx.update({d:v for d,v in recent.items() if d > result['official']})
            except Exception as exc:
                print('::warning::No supplemental exchange rates',type(exc).__name__)
        result['fx'] = max(fx)
        for key, symbol in US.items():
            accept(key, lambda: convert(yahoo(raw[key], symbol, today), fx, today).items())
    except Exception as exc:
        print('::warning::Exchange rates', type(exc).__name__)

    multiples = {}
    values = result['values'] = {}
    for k, code in VALUATIONS.items():
        try:
            index = yahoo(raw['usd'+k], BENCHMARKS[k], today) if k in BENCHMARKS else None
            cutoff = max(data['G' if k=='A' else k])
            if k in ('H','X'):
                bars = history['hkHSI' if k=='H' else 'hkHSTECH']
                cutoff = min(cutoff, max(r[0] for r in bars if r[0]<str(today) or now.hour>=17))
            values[k] = valuation(raw['val'+k], code, cutoff, index, multiples)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            print('::warning::Valuation unavailable', code)
    old = previous.get('items', {})
    for key in WATCH:
        fallback = previous_row(old.get(key), today) if isinstance(old,dict) else None
        if fallback and (key not in data or max(data[key]) < fallback['date']):
            result['items'][key] = fallback
            data.pop(key, None)
        elif key in data:
            result['items'][key] = measures(data[key])
    # If only the price or valuation source failed, retain a clearly dated reference.
    old_values = previous.get('values', {})
    if isinstance(old_values,dict):
        for key in VALUATIONS:
            old_value = old_values.get(key)
            try:
                d = date.fromisoformat(old_value['date'])
                if d > today or values.get(key,{}).get('date','') >= str(d):
                    continue
                pe,rank = old_value['pe'],old_value['rank']
                if not (0 < pe < 10000 and 0 <= rank <= 100):
                    continue
                anchor = old_value.get('anchor')
                if anchor:
                    anchor = date.fromisoformat(anchor).isoformat()
                values[key] = dict(date=str(d),pe=pe,rank=rank,anchor=anchor,saved=True)
            except (TypeError,ValueError,KeyError,AttributeError):
                pass
    # A recorded monthly decision must not change when the data vendor revises history.
    prior = previous.get('signal')
    month = str(month_info(today)[0])[:7]
    try:
        if (prior['month'] == month and len(prior['ratios']) == len(prior['dates']) == 8
            and all(type(x) in (int,float) and 0 < x < 10 for x in prior['ratios'])
            and all(date.fromisoformat(d).isoformat() == d and d[:7] == month for d in prior['dates'])):
            result['signal'] = {k:prior[k] for k in ('month','dates','ratios')}
    except (ValueError, KeyError, TypeError):
        pass
    if 'signal' not in result:
        try:
            result['signal'] = trend_signal(data, today)
        except (KeyError, ValueError) as exc:
            print('::warning::Monthly trend pending', str(exc))
    source = {k:multiples[v] for k,v in VALUATIONS.items() if v in multiples}
    result['events'] = event_chain(previous, data, source, today, base)
    # True only for a successful per-source observation. A fresh build time is not a price date.
    result['complete'] = (all(k in data for k in WATCH)
                          and all(k in source for k in VALUATIONS))
    print('Brief:', {k:r['date'] for k,r in result['items'].items()}, 'trend', result.get('signal',{}).get('month'))
    return result
