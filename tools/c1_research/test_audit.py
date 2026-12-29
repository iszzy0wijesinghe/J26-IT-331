import csv
import tempfile
import unittest
from pathlib import Path
from audit import audit, FIELDS, rain_group

class Tests(unittest.TestCase):
    def run_rows(self, rows):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'fixture.csv'
            with p.open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=sorted(FIELDS)); w.writeheader(); w.writerows(rows)
            return audit(p)
    def row(self, oid='a', split='train', **kw):
        r=dict.fromkeys(FIELDS,''); r.update(observation_id=oid,record_id=oid,split_temporal=split,observed_at='2023-01-01T00:00:00+00:00' if split=='train' else '2023-02-01T00:00:00+00:00',credibility_label='ANOMALY',train_eligible='1',value='42',rain_1h_mm='0'); r.update(kw); return r
    def test_dedup_and_holdout(self):
        a=self.row(); b=self.row('b','val'); c=self.row('c','test',rain_1h_mm='garbage'); out=self.run_rows([a,a,b,c]); self.assertEqual(out['counts']['development_duplicate'],1); self.assertEqual(out['counts']['eligible_labelled'],2); self.assertEqual(out['counts']['test_excluded'],1)
    def test_conflict(self):
        with self.assertRaises(ValueError): self.run_rows([self.row(),self.row(value='43')])
    def test_missing_target(self):
        out=self.run_rows([self.row(value=''),self.row('b','val')]); self.assertEqual(out['counts']['missing_target'],1)
    def test_crossing(self):
        out=self.run_rows([self.row(event_id='e'),self.row('b','val',event_id='e')]); self.assertEqual(out['development_event_crossings'],1)
    def test_chronology(self):
        with self.assertRaises(ValueError): self.run_rows([self.row(),self.row('b','val',observed_at='2022-01-01T00:00:00+00:00')])
    def test_rain(self):
        self.assertEqual([rain_group(x) for x in ['','0','1','-1','nan']],['MISSING','ZERO','POSITIVE','INVALID','INVALID'])
if __name__=='__main__': unittest.main()
