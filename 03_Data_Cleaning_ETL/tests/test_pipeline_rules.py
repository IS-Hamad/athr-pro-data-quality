"""Lightweight regression tests for conservative data parsing and exact pairing."""
import sys
import unittest
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'src'))
from cleaning_pipeline_v3 import (normalize_id, parse_locale_number, parse_date,
                                   find_opposite_sign_pairs)

class PipelineRules(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(normalize_id('TS-23','TS-',7),'TS-0000023')
        self.assertEqual(normalize_id('ATHR-P42','ATHR-P',3),'ATHR-P042')
        self.assertTrue(pd.isna(normalize_id('','E',4)))
    def test_numbers(self):
        self.assertEqual(parse_locale_number('14,75'),14.75)
        self.assertEqual(parse_locale_number('1,000'),1000)
        self.assertEqual(parse_locale_number('-8 h'),-8)
        self.assertTrue(pd.isna(parse_locale_number('N/A')))
    def test_dates(self):
        self.assertEqual(str(parse_date('13/02/2026').date()),'2026-02-13')
        self.assertTrue(pd.isna(parse_date('32/02/2026')))
    def test_exact_negative_pairs_identical_to_old_logic(self):
        neg=pd.DataFrame({'Employee':['E1','E1','E2'], 'Project':['P1','P1','P2'],
                          'Task Ref':['T1','T1','T2'],'Negative Hours':[-8.,-4.,-10.],
                          'Match Hours':[8.,4.,10.],'Negative Entry ID':['N1','N2','N3']})
        pos=pd.DataFrame({'Employee':['E1','E1','E1','E2'], 'Project':['P1','P1','P1','P2'],
                          'Task Ref':['T1','T1','T1','T2'], 'Candidate Positive Hours':[8.,4.,6.,10.],
                          'Candidate Positive Entry ID':['A1','A2','A3','A4'],
                          'Candidate Positive Date':pd.to_datetime(['2026-01-01']*4),
                          'Candidate Positive Activity':['Dev']*4,
                          'Candidate Positive Source Row':[2,3,4,5]})
        old=neg.merge(pos,on=['Employee','Project','Task Ref'])
        old=old[old['Candidate Positive Hours'].eq(-old['Negative Hours'])]
        new=find_opposite_sign_pairs(neg,pos)
        self.assertEqual(set(zip(old['Negative Entry ID'],old['Candidate Positive Entry ID'])),
                         set(zip(new['Negative Entry ID'],new['Candidate Positive Entry ID'])))
        self.assertEqual(len(new),3)

if __name__=='__main__':unittest.main()
