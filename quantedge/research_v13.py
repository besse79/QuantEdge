"""Private research only. Derived from local 4aa48fe and 6b7fbe5.
Run python3 -m quantedge.research_v13 < panel.json to emit a deterministic daily audit.
No persistence, broker or PAPER access. Evidence hashes do not authenticate providers.
"""
import json, hashlib, math, sys
from copy import deepcopy
from datetime import datetime, date
from pathlib import Path
from quantedge.factors import Observation, factor_snapshot, rank_factor_snapshots
PRODUCT = "QE"
P = {'version': '11.0', 'paper': False, 'initial': 500, 'fixed': 0.5, 'slippage': 0.001, 'fx': 0.001, 'stress': [1, 2], 'years': [1, 3, 5, 10], 'reference': {'USD': {'SPY': 1}, 'EUR': {'EXSA.DE': 1}, 'MIX': {'SPY': 0.5, 'EXSA.DE': 0.5}}, 'strategies': {'QE': {'signal': 'multifactoriel', 'entry': 'interdite', 'exit': 'aucune position', 'positions': 5, 'allocation': 0.2, 'admission': 'strict', 'paper': False}}}
def require(ok, message='invalid evidence'):
    if not ok:
        raise ValueError(message)


def num(x):
    require(type(x) in (float, int) and math.isfinite(x) and x >= 0)
    return x


def stamp(s):
    t = datetime.fromisoformat(s)
    require(t.utcoffset() is not None)
    return t


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False).encode()).hexdigest()


def evaluate(n, k, d, history, ccy):
    q = d['quotes'][k]
    p = num(q['raw'])
    require(p > 0)
    if len(history) < 253:
        return (None, False, 'warmup')
    review = q['review']
    require(review['accepted'] is True and review['id'] and (stamp(review['known']) <= stamp(d['close'])) and (review['window'] == digest([k, [(x.day, x.close) for x in history[-253:]]])), 'missing or mismatched review')
    if d.get('_native_admission'):
        from quantedge.v2.admission import Proof, assess
        evidence = review['admission']
        member, bars = evidence['member'], evidence['bars']
        require(member['id'] == k and member['currency'] == ccy, 'member identity')
        require(len(bars) == 253 and all(
            b['day'] == x.day and num(b['close']) == x.close
            for b, x in zip(bars, history[-253:], strict=True)), 'admission window')
        admission = assess(member, evidence['calendar'], bars, d['close'], Proof(**evidence['proof']))
        require('PIT' in admission['status'], 'PIT required ' + ','.join(admission['data']))
    factors = factor_snapshot(history[-253:], d['date'])
    ok = factors['close_above_sma200'] and factors['momentum_12_1'] > 0 and (factors['trend_50_200'] > 0)
    return ((dict(instrument_id=k, **factors), p * 0.9) if ok else None, not ok, dict(factors=factors, research_candidate=ok, native_pit=d.get("_native_admission", False),
            review=review['id'], known=review['known'], window=review['window'], paper=False))

def simulate(f, n):
    cfg = P['strategies'][n]
    symbols = sorted(f['universes'][n])
    require(symbols and len(symbols) == len(set(symbols)))
    history = {k: [] for k in symbols}
    if 'warmup' in f:
        last = ''
        for bar in f['warmup'][n]:
            require(last < bar['date'] < f['calendar'][0])
            last = bar['date']
            for k in symbols:
                q = bar['quotes'][k]
                require(stamp(q['known']).date().isoformat() == last and stamp(q['known']) < stamp(f['days'][0]['close']) and (num(q['raw']) > 0))
                history[k].append(Observation(last, q['raw']))
        require(len(f['warmup'][n]) >= (30 if n == 'W' else 252))
    book, pending = {}, {}
    cash, accrued, nav = (500.0, 0.0, 500.0)
    trace = []
    costs = dict(fee=0.0, slippage=0.0, fx_cost=0.0)
    peak = nav
    for i, d in enumerate(f['days']):
        opening_cash, opening_income, prior_nav = cash, accrued, nav
        d['_native_admission'] = f.get('native_admission') is True
        quotes = d['quotes']
        orders, notes = ([], {})
        for k in symbols:
            q = quotes[k]
            history[k].append(Observation(d['date'], q['raw']))
            if k in book:
                accrued += book[k][0] * num(q['gross_ex']) * rate(f, d, k)
        for k, (qty, stop, reason) in sorted(pending.items(), key=lambda x: x[1][0]):
            q = quotes[k]
            raw = q['raw']
            prev = f['days'][i - 1]['close']
            order = dict(symbol=k, signal=prev, available=prev, engine=f['engines'][n], reason=reason)
            price = raw * rate(f, d, k)
            cost = P['slippage'] + (P['fx'] if f['currency'][k] == 'USD' else 0)
            if qty > 0:
                if qty * price * (1 + 2 * cost) + 1 > cash:
                    notes[k] = 'insufficient cash'
                    continue
                book[k] = (qty, stop, d['date'])
            else:
                require(book.pop(k)[0] == -qty)
            cash -= qty * price + P['fixed'] + abs(qty) * price * cost
            orders.append(dict(order, quantity=qty, price_local=raw, eur_rate=rate(f,d,k),
                               fee=P['fixed'], slippage=abs(qty)*price*P['slippage'],
                               fx_cost=abs(qty)*price*(cost-P['slippage']), cash_after=cash))
        nav = cash + accrued + sum((v[0] * quotes[k]['raw'] * rate(f, d, k) for k, v in book.items()))
        expected = opening_cash - math.fsum(
            o['quantity'] * o['price_local'] * o['eur_rate'] + o['fee'] + o['slippage'] + o['fx_cost']
            for o in orders)
        require(math.isclose(cash, expected, rel_tol=0, abs_tol=1e-8), 'cash reconciliation')
        d['orders'][n] = orders
        peak = max(peak, nav)
        for order in orders:
            order.setdefault('filled', d['close'])
            for key in costs:
                costs[key] += num(order[key])
        d['accounts'][n] = dict(cash=cash, cumulative_costs=costs.copy(),
                                daily_net=nav-prior_nav, invested=nav-cash-accrued,
                                daily_cost=math.fsum(o[k] for o in orders for k in costs),
                                drawdown=nav/peak-1, distributions=accrued-opening_income,
                                accrued=accrued, positions={k: v[0] for k, v in book.items()}, nav=nav)
        pending, candidates = ({}, {})
        for k in symbols:
            p = quotes[k]['raw']
            try:
                entry, exit_now, detail = evaluate(n, k, d, history[k], f['currency'][k])
            except (KeyError, ValueError, TypeError, ArithmeticError) as err:
                notes[k] = 'blocked ' + str(err)
                if k in book:
                    raise ValueError(f'{n} held evidence missing {k}') from err
                continue
            notes.setdefault(k, detail)
            if k in book:
                units, stop, start = book[k]
                if exit_now or p <= stop:
                    pending[k] = (-units, stop, 'exit')
            elif entry and (not any((o['symbol'] == k for o in orders))):
                candidates[k] = entry
        ranked = [r['instrument_id'] for r in rank_factor_snapshots([x[0] for x in candidates.values()])]
        reserve = cash
        for k in ranked[:cfg['positions'] - len(book)]:
            p, stop = (quotes[k]['raw'], candidates[k][1])
            budget = min(reserve, nav * cfg['allocation'])
            loss = (p - stop + 0.004 * p) * rate(f, d, k)
            qty = min((budget - 1) / (p * rate(f, d, k) * 1.004), (nav * cfg.get('risk', 0.02) - 2) / loss)
            qty = math.floor(qty * 1000000.0) / 1000000.0
            if qty > 0:
                reserve -= 1 + qty * p * rate(f, d, k) * 1.004
                pending[k] = (qty, stop, 'entry')
        trace.append(dict(risk_eur={k: max(0, quotes[k]['raw']-v[1])*v[0]*rate(f,d,k)
                                    for k,v in book.items()},
                          ranking=ranked, stops={k:v[1] for k,v in book.items()},
                          known={k:quotes[k]['known'] for k in symbols}, date=d['date'], product=n, notes=notes, pending={k: list(v) for k, v in pending.items()}, orders=orders, account=d['accounts'][n]))
    return trace

def rate(f, d, k):
    return 1 if f['currency'][k] == 'EUR' else num(d['eur_per_usd'])


def scan(source):
    f = deepcopy(source)
    n = PRODUCT
    require(f['research_only'] is True and set(f['universes']) == {n})
    dates = f['calendar']
    require(dates and dates == sorted(set(dates)) == [d['date'] for d in f['days']])
    require(date.fromisoformat(f['calibration_end']) < stamp(f['freeze']).date() < date.fromisoformat(dates[0]))
    require(f['basis'] == 'raw+gross_ex')
    previous = f['freeze']
    for d in f['days']:
        require('orders' not in d and 'accounts' not in d and d['actions_complete'] is True)
        require(stamp(d['regime_known']) <= stamp(previous) < stamp(d['close']))
        require(stamp(d['close']).date().isoformat() == d['date'])
        previous = d['close']
        if any(f['currency'][k] == 'USD' for k in f['universes'][n]):
            require(stamp(d['fx_known']).date().isoformat() == d['date'] and stamp(d['fx_known']) <= stamp(d['close']))
        for k in f['universes'][n]:
            q = d['quotes'][k]
            require(stamp(q['known']).date().isoformat() == d['date'] and stamp(q['known']) <= stamp(d['close']) and num(q['raw']) > 0)
            require(f['currency'][k] in ('EUR','USD') and rate(f,d,k)>0)
        d.update(orders={}, accounts={})
    f['engines'] = {n: hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    trace = simulate(f,n)
    return dict(product=n, mode='assess' if f.get('native_admission') is True else 'V13', research_only=True, paper=False, certified=False,
                engine=f['engines'][n], source=digest(source), trace=trace)


def dashboard(report):
    """Self-contained offline statement. Escape all provider fields."""
    from html import escape
    out = ['<!doctype html><meta charset="utf-8"><title>Recherche privée</title>',
           '<style>body{font:16px system-ui;margin:4%;color:#18334a}summary{cursor:pointer;padding:10px;border-bottom:1px solid #ccd}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef5fa;padding:1em}</style>',
           f'<h1>{PRODUCT} · Recherche · PAPER désactivé</h1>',
           '<p>Exploratoire · non homologué · 500 EUR initiaux</p>']
    if not report.get('trace'):
        return ''.join(out) + '<p>N/D · aucune séance disponible</p>'
    out.append('<pre>' + escape(report['source']) + '</pre>')
    for row in reversed(report['trace']):
        account = row['account']
        blocked = any(str(x).startswith('blocked ') for x in row['notes'].values())
        status = 'Pièces incomplètes' if blocked else ('Position ouverte' if account['positions'] else 'Aucune position')
        out.append(f"""<details><summary>{escape(row['date'])} · {status} · valeur {account['nav']:.2f} €
            · disponible {account['cash']:.2f} € · {len(row['orders'])} exécution(s)</summary>""")
        for key, title in [('notes','Décisions'), ('ranking','Classement'), ('stops','Stops'),
                           ('pending','En attente'), ('orders','Exécutions'), ('account','Compte'), ('known','Dates des cours')]:
            out.append('<h3>'+title+'</h3><pre>'+escape(json.dumps(row[key], indent=2, ensure_ascii=False))+'</pre>')
        out.append('</details>')
    return ''.join(out)


if __name__ == '__main__':
    try:
        panel = json.load(sys.stdin)
        if sys.argv[1:] == ['--html']:
            require(panel['research_only'] is True and set(panel['universes']) == {PRODUCT})
            print(dashboard({} if panel.get('days') == panel.get('calendar') == [] else scan(panel)))
        else:
            print(json.dumps(scan(panel), allow_nan=False, sort_keys=True))
    except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as error:
        sys.exit(f"Invalid research panel: {error}")
