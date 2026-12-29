import unittest, tempfile
from pathlib import Path
from unittest.mock import patch
import handover as h

class Checks(unittest.TestCase):
    def test_bad_model(self):
        with tempfile.TemporaryDirectory() as d,patch('subprocess.check_output',return_value=b'wrong'):
            with self.assertRaises(SystemExit): h.artifacts(Path(d),Path(d))
            self.assertEqual(list(Path(d).iterdir()),[])
    def test_paths(self):
        for name in ['../outside.py','/x.py','C:/x.py','apps/../bad.py','apps/secret.env','data/large.csv']:
            self.assertFalse(h.wanted(name,'c1_credibility',True))
    def test_component_scope(self):
        self.assertTrue(h.wanted('components/c4_trust/c1_handoff.py','c4_trust',False))
        self.assertFalse(h.wanted('apps/ingestion/persistence.py','c4_trust',False))
    def test_changed_inventory(self):
        self.assertFalse(h.approved({'extra':'abc'}))
    def test_xml(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'x.xml'
            for body in ['','<skipped/>','<error/>','<failure/>']:
                path.write_text('<testsuite><testcase name="test_native_cutoff_and_scope">'+body+'</testcase></testsuite>')
                if body:
                    with self.assertRaises(SystemExit): h.check_xml(path)
                else: h.check_xml(path)
    def test_native_source(self):
        compile((h.HERE/'bridge_case.py').read_bytes(),'bridge_case.py','exec')
if __name__=='__main__': unittest.main(verbosity=2)
