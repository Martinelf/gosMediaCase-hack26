import pytest
from ai_service.evaluation.metrics import evaluate,word_errors


def test_no_labels_no_accuracy():
    result=evaluate([{'dataset':'real','split':'holdout','expected_status':None}])['real/holdout']
    assert result['accuracy'] is None
    assert result['wer'] is None


def test_review_does_not_inflate_accuracy_or_recall():
    rows=[dict(dataset='real',split='holdout',expected_status='violation',actual_status=s) for s in ['violation','review','error']]
    r=evaluate(rows)['real/holdout']
    assert r['accuracy']==pytest.approx(1/3)
    assert r['recall_violation']==pytest.approx(1/3)
    assert r['decision_coverage']==pytest.approx(1/3)


def test_missing_prediction_is_a_miss():
    r=evaluate([dict(dataset='real',split='holdout',expected_status='violation')])['real/holdout']
    assert r['recall_violation']==0 and r['accuracy']==0


def test_real_synthetic_and_holdout_separated():
    rows=[dict(dataset=d,split=s,expected_status='passed',actual_status='passed') for d in ['real','synthetic'] for s in ['development','holdout']]
    assert len(evaluate(rows))==4


def test_wer_normalization():
    assert word_errors('Ёжик, идёт домой.', 'ежик идет домой')==(0,3)
    assert word_errors('идет домой','идет в школу')==(2,2)
