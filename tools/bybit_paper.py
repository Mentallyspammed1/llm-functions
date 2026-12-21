#!/usr/bin/env python3
"""Bybit public-market paper-trading suite via CCXT; execution is simulated only."""
from __future__ import annotations
import argparse, json, math, os, sqlite3, sys, time
from pathlib import Path
from typing import Any

DB_PATH = Path(os.environ.get("BYBIT_PAPER_DB", Path.home()/".llm-functions"/"bybit_paper.sqlite3"))
START_BALANCE = 10000.0
# Bybit non-VIP reference taker rates; configurable per market below. Actual tiers,
# region and account fee schedule can differ. Simulation market fills are taker.
TAKER_FEES = {'spot': 0.001, 'linear': 0.00055, 'inverse': 0.00055}
MAKER_FEES = {'spot': 0.001, 'linear': 0.0002, 'inverse': 0.0001}

def _db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c=sqlite3.connect(DB_PATH); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS account(id INTEGER PRIMARY KEY CHECK(id=1), cash REAL NOT NULL, initial REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, side TEXT, qty REAL, price REAL, fee REAL, pnl REAL, status TEXT);
    CREATE TABLE IF NOT EXISTS positions(symbol TEXT PRIMARY KEY, qty REAL, avg REAL, stop_loss REAL, take_profit REAL);
    CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, ts REAL NOT NULL, trade_id INTEGER, symbol TEXT, side TEXT, tags TEXT, setup TEXT, rationale TEXT, emotion TEXT, lesson TEXT, realized_pnl REAL);
    CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT);''')
    # Upgrade old position schemas and legacy open-position cost basis once: allocate historical buy fees proportionally.
    existing_cols={r['name'] for r in c.execute('PRAGMA table_info(positions)')}
    for col in ('stop_loss','take_profit'):
        if col not in existing_cols: c.execute(f'ALTER TABLE positions ADD COLUMN {col} REAL')
    migrated=c.execute("SELECT value FROM metadata WHERE key='fee_basis_v3'").fetchone()
    if not migrated:
        # Replay fills to migrate both open cost basis and old realized PnL to fee-inclusive average cost.
        symbols=[r['symbol'] for r in c.execute('SELECT DISTINCT symbol FROM trades').fetchall()]
        for symbol in symbols:
            q=0.0; basis=0.0
            for t in c.execute('SELECT id,side,qty,price,fee FROM trades WHERE symbol=? ORDER BY id',(symbol,)).fetchall():
                tq=float(t['qty']); gross=tq*float(t['price']); f=float(t['fee'] or 0)
                if t['side']=='buy': q+=tq; basis+=gross+f
                elif t['side']=='sell' and q>0:
                    take=min(tq,q); unit_cost=basis/q; realized=(float(t['price'])-unit_cost)*take-f
                    c.execute('UPDATE trades SET pnl=? WHERE id=?',(realized,t['id']))
                    basis-=unit_cost*take; q-=take
            if q>1e-12: c.execute('UPDATE positions SET avg=? WHERE symbol=?',(basis/q,symbol))
        c.execute("INSERT OR REPLACE INTO metadata VALUES('fee_basis_v3','1')")
    c.execute('INSERT OR IGNORE INTO account VALUES(1,?,?)',(START_BALANCE,START_BALANCE)); c.commit(); return c

def _exchange(market_type='spot'):
    if market_type not in TAKER_FEES: raise ValueError('market_type must be spot, linear, or inverse')
    try: import ccxt
    except ImportError as e: raise RuntimeError('Install CCXT with: pip install ccxt') from e
    ex=ccxt.bybit({'enableRateLimit':True, 'timeout':15000, 'options':{'defaultType':market_type}})
    return ex

def _ohlcv(symbol='BTC/USDT', timeframe='1h', limit=200, market_type='spot'):
    if not 1 <= int(limit) <= 720: raise ValueError('limit must be 1..720')
    rows=_exchange(market_type).fetch_ohlcv(symbol,timeframe=timeframe,limit=int(limit))
    if not rows: raise RuntimeError('Bybit returned no candles')
    return validate_candles([{'timestamp':int(x[0]),'open':float(x[1]),'high':float(x[2]),'low':float(x[3]),'close':float(x[4]),'volume':float(x[5])} for x in rows])

def validate_candles(candles):
    if not candles: raise ValueError('candles must not be empty')
    checked=[]; previous=None
    for i,row in enumerate(candles):
        try: item={k:float(row[k]) for k in ('open','high','low','close','volume')}
        except (KeyError,TypeError,ValueError) as e: raise ValueError(f'invalid OHLCV candle at index {i}') from e
        if any(not math.isfinite(v) for v in item.values()): raise ValueError(f'non-finite OHLCV value at index {i}')
        if item['low']<=0 or item['volume']<0 or item['high']<max(item['open'],item['close'],item['low']) or item['low']>min(item['open'],item['close']): raise ValueError(f'inconsistent OHLCV candle at index {i}')
        stamp=int(row.get('timestamp',i))
        if previous is not None and stamp<=previous: raise ValueError('candle timestamps must be strictly increasing')
        previous=stamp; checked.append({'timestamp':stamp,**item})
    return checked

def _ema(a,n):
    out=[]; k=2/(n+1); v=None
    for x in a: v=x if v is None else x*k+v*(1-k); out.append(v)
    return out

def indicators(candles):
    candles=validate_candles(candles)
    if len(candles)<2: raise ValueError('at least two candles are required for indicators')
    c=[x['close'] for x in candles]; h=[x['high'] for x in candles]; l=[x['low'] for x in candles]; v=[x['volume'] for x in candles]
    def sma(x,n): return sum(x[-n:])/min(n,len(x))
    gains=[]; losses=[]
    for i in range(1,len(c)):
        d=c[i]-c[i-1]; gains.append(max(d,0)); losses.append(max(-d,0))
    period=min(14,len(gains)); ag=sum(gains[-period:])/period if period else 0; al=sum(losses[-period:])/period if period else 0
    rsi=100 if al==0 and ag else (0 if not al else 100-100/(1+ag/al))
    tr=[max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(1,len(c))]
    atr=sum(tr[-min(14,len(tr)):])/min(14,len(tr)) if tr else 0
    e12,e26=_ema(c,12)[-1],_ema(c,26)[-1]; macd=e12-e26
    mid=sma(c,min(20,len(c))); sd=math.sqrt(sum((x-mid)**2 for x in c[-min(20,len(c)):])/min(20,len(c)))
    obv=0
    for i in range(1,len(c)): obv += v[i] if c[i]>c[i-1] else (-v[i] if c[i]<c[i-1] else 0)
    return {'rsi_14':round(rsi,4),'ema_9':round(_ema(c,9)[-1],8),'ema_21':round(_ema(c,21)[-1],8),'ema_50':round(_ema(c,50)[-1],8),'macd':round(macd,8),'macd_signal':round(_ema([_ema(c,12)[i]-_ema(c,26)[i] for i in range(len(c))],9)[-1],8),'atr_14':round(atr,8),'bollinger_20':{'upper':round(mid+2*sd,8),'middle':round(mid,8),'lower':round(mid-2*sd,8)},'volume_sma_20':round(sma(v,min(20,len(v))),6),'obv':round(obv,6),'returns_pct':round((c[-1]/c[0]-1)*100,4),'last':c[-1]}

def _ticker(symbol,market_type='spot'):
    x=_exchange(market_type).fetch_ticker(symbol)
    return {k:x.get(k) for k in ('symbol','timestamp','datetime','last','bid','ask','high','low','baseVolume','quoteVolume','percentage')}

def _paper_order(symbol,side,qty,price=None,stop_loss=None,take_profit=None,market_type='spot',fee_rate=None,setup='',rationale='',tags='',emotion='',lesson=''):
    side=side.lower(); qty=float(qty)
    if side not in ('buy','sell'): raise ValueError('side must be buy or sell')
    if not math.isfinite(qty) or qty<=0: raise ValueError('qty must be positive and finite')
    if market_type not in TAKER_FEES: raise ValueError('market_type must be spot, linear, or inverse')
    if stop_loss is not None:
        stop_loss=float(stop_loss)
        if not math.isfinite(stop_loss) or stop_loss<=0: raise ValueError('stop_loss must be positive and finite')
    if take_profit is not None:
        take_profit=float(take_profit)
        if not math.isfinite(take_profit) or take_profit<=0: raise ValueError('take_profit must be positive and finite')
    tick=_ticker(symbol,market_type) if price is None else {}
    default_px=(tick.get('ask') if side=='buy' else tick.get('bid')) or tick.get('last')
    px=float(price if price is not None else default_px)
    if not math.isfinite(px) or px<=0: raise ValueError('price must be positive and finite')
    rate=TAKER_FEES[market_type] if fee_rate is None else float(fee_rate)
    if not math.isfinite(rate) or not 0 <= rate <= 0.1: raise ValueError('fee_rate must be between 0 and 0.1 (fraction)')
    fee=qty*px*rate; c=_db(); c.execute('BEGIN IMMEDIATE')
    cash,initial=c.execute('SELECT cash,initial FROM account WHERE id=1').fetchone()
    pos=c.execute('SELECT * FROM positions WHERE symbol=?',(symbol,)).fetchone(); oldq,avg=(pos['qty'],pos['avg']) if pos else (0,0)
    if side=='buy':
        cost=qty*px+fee
        if cost>cash: c.rollback(); raise ValueError(f'insufficient paper cash: need {cost:.2f}, available {cash:.2f}')
        newq=oldq+qty; newavg=(oldq*avg+qty*px+fee)/newq; cash-=cost; realized=0
    else:
        if qty>oldq+1e-12: c.rollback(); raise ValueError(f'cannot sell {qty}: paper long position is {oldq}')
        newq=oldq-qty; newavg=avg if newq>1e-12 else 0; realized=(px-avg)*qty-fee; cash+=qty*px-fee
    if newq>1e-12:
        sl=stop_loss if side=='buy' and stop_loss is not None else (pos['stop_loss'] if pos and 'stop_loss' in pos.keys() else None)
        tp=take_profit if side=='buy' and take_profit is not None else (pos['take_profit'] if pos and 'take_profit' in pos.keys() else None)
        if side=='buy' and sl is not None and float(sl)>=px: c.rollback(); raise ValueError('long stop_loss must be below fill price')
        if side=='buy' and tp is not None and float(tp)<=px: c.rollback(); raise ValueError('long take_profit must be above fill price')
        c.execute('INSERT OR REPLACE INTO positions(symbol,qty,avg,stop_loss,take_profit) VALUES(?,?,?,?,?)',(symbol,newq,newavg,sl,tp))
    else: c.execute('DELETE FROM positions WHERE symbol=?',(symbol,))
    c.execute('UPDATE account SET cash=? WHERE id=1',(cash,)); ts=time.time(); cur=c.execute('INSERT INTO trades(ts,symbol,side,qty,price,fee,pnl,status) VALUES(?,?,?,?,?,?,?,?)',(ts,symbol,side,qty,px,fee,realized,'filled_simulated')); trade_id=cur.lastrowid
    c.execute('INSERT INTO journal(ts,trade_id,symbol,side,tags,setup,rationale,emotion,lesson,realized_pnl) VALUES(?,?,?,?,?,?,?,?,?,?)',(ts,trade_id,symbol,side,tags,setup,rationale,emotion,lesson,realized)); c.commit()
    return {'mode':'PAPER_ONLY','status':'filled_simulated','symbol':symbol,'side':side,'qty':qty,'price':px,'fee':fee,'fee_rate':rate,'fee_type':'taker','market_type':market_type,'realized_pnl':realized,'entry_cost_basis_includes_entry_fee':True,'cash':cash,'stop_loss_note':stop_loss,'take_profit_note':take_profit,'warning':'No live order was sent. Brackets are simulated and require monitor_positions calls; not a background watcher.'}

def _pivots(candles, left=3, right=3):
    highs=[]; lows=[]
    for i in range(left, len(candles)-right):
        h=candles[i]['high']; lo=candles[i]['low']
        if all(h >= candles[j]['high'] for j in range(i-left,i+right+1) if j!=i): highs.append((i,h))
        if all(lo <= candles[j]['low'] for j in range(i-left,i+right+1) if j!=i): lows.append((i,lo))
    return highs,lows

def trend_analysis(candles):
    if len(candles)<30: raise ValueError('trend analysis needs at least 30 candles')
    ind=indicators(candles); highs,lows=_pivots(candles); close=ind['last']; atr=ind['atr_14']
    # Cluster pivot prices within 0.35 ATR; display closest zones, not false precision.
    def zones(points):
        clusters=[]
        for idx,price in points:
            hit=next((z for z in clusters if abs(z['price']-price)<=max(atr*.35,price*.001)),None)
            if hit:
                hit['price']=(hit['price']*hit['touches']+price)/(hit['touches']+1); hit['touches']+=1; hit['last_index']=idx
            else: clusters.append({'price':price,'touches':1,'last_index':idx})
        return sorted(clusters,key=lambda z:(abs(z['price']-close),-z['touches']))[:8]
    supports=[z for z in zones(lows) if z['price']<=close]; resistances=[z for z in zones(highs) if z['price']>=close]
    # Fibonacci retracement from the latest confirmed swing leg.
    fib=None
    if highs and lows:
        hi_i,hi=max(highs,key=lambda x:x[0]); lo_i,lo=max(lows,key=lambda x:x[0])
        if hi_i>lo_i:
            high=candles[hi_i]['high']; low=candles[lo_i]['low']; direction='up'
            fib={f'{r:.1%}':round(high-(high-low)*r,8) for r in (.236,.382,.5,.618,.786)}
        else:
            low_i,lowv=max(lows,key=lambda x:x[0]); high_i,highv=max((x for x in highs if x[0]>low_i),default=(None,None),key=lambda x:x[0])
            if high_i is not None:
                high=highv; low=lowv; direction='down'; fib={f'{r:.1%}':round(low+(high-low)*r,8) for r in (.236,.382,.5,.618,.786)}
        if fib: fib={'swing_direction':direction,'swing_low':low,'swing_high':high,'retracements':fib,'extensions':{f'{r:.1%}':round(high+(high-low)*(r-1),8) if direction=='up' else round(low-(high-low)*(r-1),8) for r in (1.272,1.618)}}
    ema_up=ind['ema_9']>ind['ema_21']>ind['ema_50']; ema_down=ind['ema_9']<ind['ema_21']<ind['ema_50']
    structure='higher_highs_higher_lows' if len(highs)>=2 and len(lows)>=2 and highs[-1][1]>highs[-2][1] and lows[-1][1]>lows[-2][1] else 'lower_highs_lower_lows' if len(highs)>=2 and len(lows)>=2 and highs[-1][1]<highs[-2][1] and lows[-1][1]<lows[-2][1] else 'mixed_or_unconfirmed'
    bias='bullish' if ema_up and ind['macd']>ind['macd_signal'] else 'bearish' if ema_down and ind['macd']<ind['macd_signal'] else 'range_or_mixed'
    return {'symbol':None,'last':close,'trend':{'bias':bias,'structure':structure,'ema_alignment':'bullish' if ema_up else 'bearish' if ema_down else 'mixed','rsi':ind['rsi_14'],'macd':ind['macd'],'atr':atr,'atr_pct':round(atr/close*100,4)},'support_zones':supports,'resistance_zones':resistances,'fibonacci':fib,'candle_count':len(candles),'note':'Pivot levels are retrospective and can repaint until right-side confirmation bars close.'}

def trade_plan(candles, side='buy', entry=None, risk_pct=1.0, account_balance=10000.0, rr=2.0, stop_atr=1.5, market_type='spot'):
    side=side.lower()
    if side not in ('buy','sell'): raise ValueError('side must be buy or sell')
    if market_type=='spot' and side=='sell': raise ValueError('spot sell plans require an existing long position; use linear/inverse for directional short plans')
    if not 0<risk_pct<=10 or account_balance<=0 or rr<=0 or stop_atr<=0: raise ValueError('risk_pct must be (0,10], balance, rr and stop_atr must be positive')
    ind=indicators(candles); entry=float(entry if entry is not None else ind['last']); atr=ind['atr_14']
    if atr<=0 or entry<=0: raise ValueError('cannot form plan without positive price and ATR')
    dist=atr*stop_atr; stop=entry-dist if side=='buy' else entry+dist
    target=entry+dist*rr if side=='buy' else entry-dist*rr
    risk_cash=account_balance*risk_pct/100
    qty=risk_cash/dist
    fee=TAKER_FEES[market_type]; estimated_round_trip_fees=qty*entry*fee*2
    return {'mode':'PAPER_ONLY','side':side,'entry':entry,'stop_loss':round(stop,8),'take_profit':round(target,8),'risk_reward':rr,'stop_distance':round(dist,8),'risk_budget':round(risk_cash,2),'position_qty_estimate':round(qty,8),'notional_estimate':round(qty*entry,2),'estimated_taker_fees_round_trip':round(estimated_round_trip_fees,2),'fee_rate_per_side':fee,'market_type':market_type,'atr':atr,'warning':'Position sizing is linear quote-notional approximation; excludes slippage, funding, contract multiplier, liquidation, and execution rules. No orders are placed.'}

def run(action='help',symbol='BTC/USDT',timeframe='1h',limit=200,side='buy',qty=None,price=None,risk_pct=1.0,stop_loss=None,take_profit=None,market_type='spot',fee_rate=None,account_balance=10000.0,rr=2.0,stop_atr=1.5,setup='',rationale='',tags='',emotion='',lesson='',journal_text=''):
    action=action.lower()
    if action in ('ticker','market_snapshot'): return _ticker(symbol,market_type)
    if action=='set_brackets':
        if stop_loss is None and take_profit is None: raise ValueError('provide stop_loss and/or take_profit')
        c=_db(); pos=c.execute('SELECT * FROM positions WHERE symbol=?',(symbol,)).fetchone()
        if not pos: raise ValueError('no open position for symbol')
        sl=float(stop_loss) if stop_loss is not None else pos['stop_loss']; tp=float(take_profit) if take_profit is not None else pos['take_profit']
        if sl is not None and (not math.isfinite(sl) or sl<=0 or sl>=pos['avg']): raise ValueError('long stop_loss must be positive, finite, and below average cost')
        if tp is not None and (not math.isfinite(tp) or tp<=pos['avg']): raise ValueError('long take_profit must be finite and above average cost')
        c.execute('UPDATE positions SET stop_loss=?,take_profit=? WHERE symbol=?',(sl,tp,symbol)); c.commit(); return {'symbol':symbol,'stop_loss':sl,'take_profit':tp,'saved':True,'monitoring':'manual: call monitor_positions'}
    if action=='monitor_positions':
        c=_db(); events=[]
        for pos in c.execute('SELECT * FROM positions').fetchall():
            if pos['stop_loss'] is None and pos['take_profit'] is None: continue
            tick=_ticker(pos['symbol'],market_type); raw_mark=tick.get('bid') or tick.get('last')
            if raw_mark is None or not math.isfinite(float(raw_mark)) or float(raw_mark)<=0:
                events.append({'symbol':pos['symbol'],'status':'skipped','reason':'no valid bid/last quote'}); continue
            mark=float(raw_mark)
            reason='stop_loss' if pos['stop_loss'] is not None and mark<=pos['stop_loss'] else 'take_profit' if pos['take_profit'] is not None and mark>=pos['take_profit'] else None
            if reason:
                result=_paper_order(pos['symbol'],'sell',pos['qty'],mark,market_type=market_type,setup='bracket_exit',rationale=f'{reason} triggered at observed bid/last',tags=reason)
                events.append({'symbol':pos['symbol'],'trigger':reason,'observed_price':mark,'result':result})
        return {'mode':'PAPER_ONLY','events':events,'open_positions_checked':True,'note':'This is a one-shot check only; run repeatedly or schedule externally.'}
    if action=='trade_plan':
        bars=_ohlcv(symbol,timeframe,limit,market_type); out=trade_plan(bars,side,price,risk_pct,account_balance,rr,stop_atr,market_type); out['symbol']=symbol; out['timeframe']=timeframe; return out
    if action in ('ohlcv','candles','indicators','signal','technical_analysis','backtest','trend_analysis','support_resistance','fibonacci'):
        bars=_ohlcv(symbol,timeframe,limit,market_type)
        if action in ('trend_analysis','support_resistance','fibonacci'):
            out=trend_analysis(bars); out['symbol']=symbol; out['timeframe']=timeframe
            if action=='support_resistance': return {'symbol':symbol,'support_zones':out['support_zones'],'resistance_zones':out['resistance_zones'],'atr':out['trend']['atr']}
            if action=='fibonacci': return {'symbol':symbol,'fibonacci':out['fibonacci']}
            return out
        if action in ('ohlcv','candles'): return {'symbol':symbol,'timeframe':timeframe,'candles':bars}
        ta=indicators(bars); price_now=ta['last']; ta['symbol']=symbol; ta['timeframe']=timeframe
        if action in ('signal','technical_analysis'):
            score=(ta['ema_9']>ta['ema_21'])+(ta['macd']>ta['macd_signal'])+(ta['rsi_14']<70)+(ta['last']>ta['bollinger_20']['middle'])
            ta['signal']='buy' if score>=3 else ('sell' if score<=1 else 'neutral'); ta['score']=int(score); ta['confidence_pct']=round(abs(score-2)*25,1); ta['disclaimer']='Indicators are descriptive, not financial advice.'
        if action=='backtest':
            # Transparent EMA crossover, close-to-close, fee charged on each side.
            closes=[x['close'] for x in bars]; fast=_ema(closes,9); slow=_ema(closes,21); cash=10000.; units=0.; entries=0; equity=[]
            for i in range(1,len(closes)):
                if units==0 and fast[i]>slow[i] and fast[i-1]<=slow[i-1]: units=cash/(closes[i]*(1+TAKER_FEES[market_type])); cash=0; entries+=1
                elif units and fast[i]<slow[i] and fast[i-1]>=slow[i-1]: cash=units*closes[i]*(1-TAKER_FEES[market_type]); units=0
                equity.append(cash+units*closes[i])
            ta['backtest']={'strategy':'EMA 9/21 long-only crossover','starting_balance':10000,'ending_equity':round(cash+units*closes[-1],2),'return_pct':round(((cash+units*closes[-1])/10000-1)*100,2),'entries':entries,'fee_rate_per_side':TAKER_FEES[market_type],'caveat':'Bar-close simulation; excludes slippage, spread, partial fills and survivorship bias.'}
        return ta
    if action in ('paper_order','place_order','buy','sell'):
        if qty is None: raise ValueError('qty is required')
        return _paper_order(symbol, 'buy' if action=='buy' else 'sell' if action=='sell' else side, qty, price,stop_loss,take_profit,market_type,fee_rate,setup,rationale,journal_text or tags,emotion,lesson)
    c=_db()
    if action in ('account','paper_account'):
        a=dict(c.execute('SELECT cash,initial FROM account WHERE id=1').fetchone()); rows=[dict(x) for x in c.execute('SELECT * FROM positions')]; marks={}
        for p in rows:
            try: t=_ticker(p['symbol'],market_type); marks[p['symbol']]=t.get('bid') or t.get('last')
            except Exception: marks[p['symbol']]=None
        unrealized=sum((marks[x['symbol']]-x['avg'])*x['qty'] for x in rows if marks[x['symbol']] is not None)
        gross_equity=a['cash']+sum((marks[x['symbol']] if marks[x['symbol']] is not None else x['avg'])*x['qty'] for x in rows)
        close_fees=sum((marks[x['symbol']] or x['avg'])*x['qty']*TAKER_FEES[market_type] for x in rows)
        return {'mode':'PAPER_ONLY','cash':a['cash'],'positions':rows,'marks':marks,'unrealized_pnl_before_exit_fee':unrealized,'estimated_close_fees':close_fees,'unrealized_pnl_net_of_estimated_exit_fee':unrealized-close_fees,'gross_equity':gross_equity,'net_liquidation_equity':gross_equity-close_fees,'initial_balance':a['initial'],'market_type':market_type}
    if action in ('positions','open_positions'): return [dict(x) for x in c.execute('SELECT * FROM positions')]
    if action in ('journal','trade_journal'): return [dict(x) for x in c.execute('SELECT * FROM journal ORDER BY id DESC LIMIT 200')]
    if action=='journal_add':
        if not journal_text and not rationale and not lesson: raise ValueError('provide journal_text, rationale, or lesson')
        cur=c.execute('INSERT INTO journal(ts,symbol,tags,rationale,emotion,lesson) VALUES(?,?,?,?,?,?)',(time.time(),symbol,tags,journal_text or rationale,emotion,lesson)); c.commit(); return {'journal_id':cur.lastrowid,'saved':True,'symbol':symbol}
    if action in ('history','trades'): return [dict(x) for x in c.execute('SELECT * FROM trades ORDER BY id DESC LIMIT 100')]
    if action=='pnl_report':
        rows=[dict(x) for x in c.execute('SELECT * FROM trades ORDER BY id')]; realized=sum(float(x['pnl'] or 0) for x in rows); fees=sum(float(x['fee'] or 0) for x in rows); wins=sum(1 for x in rows if x['side']=='sell' and x['pnl']>0); closed=sum(1 for x in rows if x['side']=='sell'); return {'realized_net_pnl':realized,'fees_paid':fees,'closed_trade_count':closed,'winning_closes':wins,'win_rate_pct':round(wins/closed*100,2) if closed else None,'trade_count':len(rows),'note':'Realized PnL includes entry fees allocated into average cost and exit fees.'}
    if action=='reset':
        c.execute('DELETE FROM positions'); c.execute('DELETE FROM trades'); c.execute('DELETE FROM journal'); c.execute('UPDATE account SET cash=?,initial=? WHERE id=1',(START_BALANCE,START_BALANCE)); c.commit(); return {'mode':'PAPER_ONLY','reset':True,'cash':START_BALANCE}
    if action=='health_check':
        try: return {'ok':True,'mode':'PAPER_ONLY','exchange':'bybit','server_time':_exchange(market_type).fetch_time(),'market_type':market_type,'ccxt':True,'database':str(DB_PATH)}
        except Exception as e: return {'ok':False,'mode':'PAPER_ONLY','error':str(e)}
    if action=='help': return {'actions':['health_check','ticker','ohlcv','indicators','signal','trend_analysis','support_resistance','fibonacci','trade_plan','backtest','paper_order','account','positions','history','journal','journal_add','pnl_report','set_brackets','monitor_positions','reset'],'default_balance':START_BALANCE,'fee_rates_taker':TAKER_FEES,'fee_rates_maker_reference':MAKER_FEES,'execution':'simulated only'}
    raise ValueError(f'unknown action: {action}')

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--action',default='help'); p.add_argument('--symbol',default='BTC/USDT'); p.add_argument('--timeframe',default='1h'); p.add_argument('--limit',type=int,default=200); p.add_argument('--side',default='buy'); p.add_argument('--qty',type=float); p.add_argument('--price',type=float); p.add_argument('--risk_pct',type=float,default=1.0); p.add_argument('--stop_loss',type=float); p.add_argument('--take_profit',type=float); p.add_argument('--market_type',choices=('spot','linear','inverse'),default='spot'); p.add_argument('--fee_rate',type=float); p.add_argument('--account_balance',type=float,default=10000.0); p.add_argument('--rr',type=float,default=2.0); p.add_argument('--stop_atr',type=float,default=1.5); p.add_argument('--setup',default=''); p.add_argument('--rationale',default=''); p.add_argument('--tags',default=''); p.add_argument('--emotion',default=''); p.add_argument('--lesson',default=''); p.add_argument('--journal_text',default=''); a=p.parse_args()
    try: print(json.dumps(run(**vars(a)),indent=2,default=str))
    except Exception as e: print(json.dumps({'error':str(e),'mode':'PAPER_ONLY'}),file=sys.stderr); sys.exit(1)
if __name__=='__main__': main()
