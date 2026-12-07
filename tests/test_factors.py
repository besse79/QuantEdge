import unittest
from datetime import date,timedelta
from quantedge.factors import Observation,factor_snapshot,momentum_score,rank_factor_snapshots

class FactorsTest(unittest.TestCase):
 def test_future_prices_never_change_historical_score(self):
  rows=[Observation((date(2024,1,1)+timedelta(days=i)).isoformat(),100+i) for i in range(260)]
  asof=rows[-1].day
  before=momentum_score(rows,asof)
  after=momentum_score(rows+[Observation('2026-01-01',100000)],asof)
  self.assertEqual(before,after)
  self.assertFalse(before['paper_eligible'])
 def test_short_history_rejected(self):
  with self.assertRaises(ValueError): momentum_score([], '2026-01-01')

 def test_factor_snapshot_is_point_in_time_and_research_only(self):
  rows=[Observation((date(2024,1,1)+timedelta(days=i)).isoformat(),100+i) for i in range(260)]
  asof=rows[-1].day
  before=factor_snapshot(rows,asof)
  after=factor_snapshot(rows+[Observation('2026-01-01',100000)],asof)
  self.assertEqual(before,after)
  self.assertEqual(before['as_of'],asof)
  self.assertFalse(before['paper_eligible'])
  self.assertGreater(before['momentum_12_1'],0)
  self.assertGreater(before['trend_50_200'],0)
  self.assertLessEqual(before['max_drawdown_252d'],0)
  self.assertGreaterEqual(before['annualized_volatility_63d'],0)

 def test_factor_snapshot_rejects_duplicate_days_and_bad_prices(self):
  rows=[Observation((date(2024,1,1)+timedelta(days=i)).isoformat(),100+i) for i in range(260)]
  with self.assertRaisesRegex(ValueError,'duplicate'):
   factor_snapshot(rows+[rows[-1]],rows[-1].day)
  with self.assertRaisesRegex(ValueError,'invalid close'):
   factor_snapshot(rows[:-1]+[Observation(rows[-1].day,0)],rows[-1].day)

 def test_cross_section_rank_is_deterministic_and_transparent(self):
  rows=[
   {'instrument_id':'b','momentum_12_1':.2,'trend_50_200':.1,
    'annualized_volatility_63d':.3,'max_drawdown_252d':-.2},
   {'instrument_id':'a','momentum_12_1':.2,'trend_50_200':.1,
    'annualized_volatility_63d':.1,'max_drawdown_252d':-.05},
   {'instrument_id':'c','momentum_12_1':.1,'trend_50_200':.2,
    'annualized_volatility_63d':.1,'max_drawdown_252d':-.05},
  ]
  ranked=rank_factor_snapshots(rows)
  self.assertEqual([x['instrument_id'] for x in ranked],['a','b','c'])
  self.assertEqual([x['rank'] for x in ranked],[1,2,3])
  self.assertTrue(all(not x['paper_eligible'] for x in ranked))

 def test_cross_section_rejects_ambiguous_or_invalid_rows(self):
  row={'instrument_id':'a','momentum_12_1':.2,'trend_50_200':.1,
       'annualized_volatility_63d':.3,'max_drawdown_252d':-.2}
  with self.assertRaisesRegex(ValueError,'duplicate'):
   rank_factor_snapshots([row,row])
  with self.assertRaisesRegex(ValueError,'invalid factor'):
   rank_factor_snapshots([{**row,'momentum_12_1':float('nan')}])
