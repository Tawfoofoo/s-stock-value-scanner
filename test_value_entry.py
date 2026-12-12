import unittest
from value_entry import describe, entry_reason, snapshot


def row(p, f=120, q=75, c='Medium'):
    return dict(p=p, f=f, u=(f/p-1)*100, q=q, c=c)


class AttributionTest(unittest.TestCase):
    def test_price(self):
        self.assertTrue(describe(row(110), row(99)).startswith('Price Driven'))
    def test_valuation(self):
        self.assertTrue(describe(row(100, 110), row(100, 125)).startswith('Valuation Upgrade'))
    def test_quality(self):
        self.assertTrue(describe(row(90, q=65), row(90)).startswith('Fundamental/Confidence Driven'))
    def test_confidence(self):
        self.assertTrue(describe(row(90, c='Low'), row(90)).startswith('Fundamental/Confidence Driven'))
    def test_mixed(self):
        self.assertTrue(describe(row(110), row(99, 130)).startswith('Mixed Driven'))
    def test_no_transition(self):
        self.assertTrue(describe(row(90), row(89)).startswith('Unknown'))
    def test_missing(self):
        self.assertTrue(describe(None, row(89)).startswith('Unknown'))
    def test_bad_data(self):
        self.assertTrue(describe(dict(row(90), p=0), row(89)).startswith('Unknown'))
    def test_same_stamp(self):
        a = {'stamp':'2026-12-12T06:00:00+00:00','rows':{'X':row(110)}}
        self.assertTrue(entry_reason(a,a,'X').startswith('Unknown'))
    def test_snapshot(self):
        a = snapshot([{'Ticker':'X','Price ($)':100,'Fair Price ($)':120,'Upside (%)':20,'Quality Score':75,'Valuation Confidence':'Medium','CDC Zone':'Red'}], '2026-12-12T06:00:00+00:00')
        self.assertEqual(a['rows']['X']['p'],100)
        self.assertEqual(a['rows']['X']['cdc'],'Red')
    def test_real_entry(self):
        for old,new,f,q in [(48.60,46.58,57.01059964664361,70),(54.4,52.58,63.4859563959883,70),(115.57,107.03,130.72027888085435,75),(166.35,163.99,197.05841924398615,84)]:
            self.assertTrue(describe(row(old,f,q),row(new,f,q)).startswith('Price Driven'))

if __name__ == '__main__':
    unittest.main()
