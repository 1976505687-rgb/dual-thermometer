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


def valuation(raw, code, cutoff, index=None, keep=None):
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
            estimates = valuation(raw['val'+k], INDEX_PE[k], last, idx)
            if estimates['date'] == last:
                row['valuation'] = estimates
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
    urls['fed'] = 'https://www.federalreserve.gov/releases/h10/hist/dat00_ch.htm'
    def download(k):
        try:
            if urls[k].startswith('https://query1.finance.yahoo.com/'):
                try:
                    response = get(urls[k])
                    symbol = urls[k].split('/')[-1].split('?')[0]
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

    result = dict(checked=now.strftime('%Y-%m-%d %H:%M'), items={}, indices=broad_indices(history,raw,now))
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
