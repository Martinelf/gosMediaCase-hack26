from types import SimpleNamespace
import pytest
from ai_service.app.llm.semantic import SemanticResult, Assessment, Evidence, ground_assessments, analyze_semantics
from ai_service.app.schemas.contract import AnalyzeRequest, Criteria, Segment
from ai_service.app.transcription.media import GigaAMTranscriber, validate_segments
from ai_service.app.utils.files import ProcessingError


def req():
    return AnalyzeRequest(file_path='a.mp4',declared_type='news',declared_title='Строительство школы',
                          criteria=Criteria(region='Красноярский край',topics=['Образование']))


def test_quote_must_exist_and_time_comes_from_segment():
    segments=[Segment(start=12.25,end=19,text='В Красноярске строится школа.')]
    result=SemanticResult(assessments=[Assessment(name='topic',status='passed',reason='Школа',evidence=[Evidence(segment_id=0,quote='строится школа')])])
    checks=ground_assessments(result,segments,req())
    assert checks[0].status=='passed'
    assert checks[0].timestamp==12.25
    result.assessments[0].evidence[0].quote='Открыли больницу'
    assert ground_assessments(result,segments,req())[0].status=='review'


def test_no_evidence_or_invalid_segment_cannot_prove_violation():
    for evidence in [[],[Evidence(segment_id=99,quote='x')]]:
        result=SemanticResult(assessments=[Assessment(name='topic',status='violation',reason='x',evidence=evidence)])
        assert ground_assessments(result,[],req())[0].status=='review'


def test_unknown_criteria_cannot_pass_even_with_quote():
    request=req(); request.criteria.topics=[]
    segments=[Segment(start=0,end=1,text='школа')]
    result=SemanticResult(assessments=[Assessment(name='topic',status='passed',reason='x',evidence=[Evidence(segment_id=0,quote='школа')])])
    assert ground_assessments(result,segments,request)[0].status=='review'


def test_unavailable_llm_is_error():
    class Client:
        def generate(self,*args): raise ProcessingError('no model')
    result,checks=analyze_semantics(Client(),req(),[Segment(start=0,end=1,text='x')])
    assert checks[0].status=='error'


@pytest.mark.parametrize('result', ['текст', {'text':'текст'}, SimpleNamespace(text='текст'), {'e2e':SimpleNamespace(text='текст')}])
def test_gigaam_response_versions(result):
    assert GigaAMTranscriber.result_text(result)=='текст'


def test_invalid_timestamps():
    with pytest.raises(ValueError): validate_segments([Segment(start=2,end=1,text='x')],10)
    with pytest.raises(ValueError): validate_segments([Segment(start=0,end=11,text='x')],10)
