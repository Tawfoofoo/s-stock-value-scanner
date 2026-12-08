"""US V6 quality ablation; research only, no CDC/LINE/production changes.
Inputs are newest-first annual series. Historical research needs point-in-time
filings and universe membership; a snapshot is NOT a return backtest.
"""
import math
import unittest


def finite(x):
    return isinstance(x, (int, float)) and math.isfinite(x)


def valid(series):
    return len(series) >= 3 and all(finite(x) for x in series)


def compare_quality(roe, de, fcf, revenue, earnings, conversion):
    """Replicate V6 for valid numeric inputs, then remove FCF-history bonus.
    Missing values receive no component credit, as in V6. Confidence is
    reported separately; it is not used as a new qualification gate here.
    """
    score = 0
    if finite(roe):
        score += 15 if roe >= .20 else 10 if roe >= .12 else 5 if roe > 0 else 0
    if finite(conversion):
        score += 10 if conversion >= 1 else 6 if conversion >= .7 else 0
    if finite(de) and de >= 0:
        score += 20 if de <= .5 else 14 if de <= 1 else 7 if de <= 2 else 0
    bonus = 0
    if valid(fcf):
        score += 15 if all(v > 0 for v in fcf) else 7 if sum(v > 0 for v in fcf) >= len(fcf) - 1 else 0
        score += 10 if fcf[0] >= fcf[-1] > 0 else 5 if fcf[0] > 0 else 0
        bonus = 10 if len(fcf) >= 4 and all(v > 0 for v in fcf) else 0
    for values in (revenue, earnings):
        if valid(values):
            score += 10 if values[0] > values[-1] > 0 else 5 if values[0] > 0 else 0
    covered = sum([finite(roe), finite(de) and de >= 0, valid(fcf), valid(revenue), valid(earnings), finite(conversion)])
    return {'baseline': min(100, score + bonus), 'candidate': 100 * score / 90,
            'fcf_bonus': bonus, 'coverage_fields': covered, 'coverage_total': 6,
            'fcf_years': sum(finite(x) for x in fcf),
            'data_status': 'COMPLETE' if covered == 6 else 'NEEDS REVIEW'}


class QualityResearchTest(unittest.TestCase):
    def score(self, fcf, **kwargs):
        inputs = dict(roe=.25, de=.3, fcf=fcf, revenue=[130,120,100], earnings=[20,15,10], conversion=1.2)
        inputs.update(kwargs)
        return compare_quality(**inputs)

    def test_bonus_removed(self):
        a, b = self.score([130,120,100]), self.score([130,120,110,100])
        self.assertEqual((a['baseline'], b['baseline']), (90,100))
        self.assertEqual((a['candidate'], b['candidate']), (100,100))
    def test_negative_cash_flow_penalized(self):
        self.assertLess(self.score([130,-5,110,100])['candidate'],100)
    def test_declining_cash_flow_penalized(self):
        self.assertLess(self.score([100,110,120,130])['candidate'],100)
    def test_missing_is_not_quality(self):
        a=self.score([130,120,100], roe=None)
        self.assertEqual(a['data_status'],'NEEDS REVIEW')
        self.assertEqual(a['coverage_fields'],5)
        self.assertLess(a['candidate'],100)
    def test_score_range(self):
        a=self.score([0,0,0],roe=-1,de=10,revenue=[0,1,2],earnings=[-1,-2,-3],conversion=0)
        self.assertEqual(a['candidate'],0)
    def test_missing_fcf(self):
        self.assertEqual(self.score([100,None,90])['data_status'],'NEEDS REVIEW')
    def test_bonus_removed_does_not_remove_fcf_credit(self):
        self.assertGreater(self.score([100,90,80])['candidate'],self.score([-100,-90,-80])['candidate'])

if __name__ == '__main__':
    unittest.main()
