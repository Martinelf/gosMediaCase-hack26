from pathlib import Path
from zipfile import ZipFile
import pytest
from ai_service.app.config import Settings
from ai_service.app.documents.reader import read_document, ReadDocument, TextBlock
from ai_service.app.documents.criteria import combine, local_facts, Fact, extract_details, contract_response
from ai_service.app.documents.checks import finances_from_tables, check_documents
from ai_service.app.schemas.contract import DocumentRequest, Reference, CheckDocumentsRequest, Criteria
from ai_service.app.llm.client import GigaChatClient
from ai_service.app.utils.files import ProcessingError


@pytest.fixture
def request_data():
    return DocumentRequest(report_id='1',organization='test',project='test',month=12,year=2026,documents=[])


def test_docx_offline_reader(tmp_path):
    path = tmp_path / 'test.docx'
    with ZipFile(path,'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Хронометраж расширенного видеоматериала составляет не менее 2 минут 20 секунд.</w:t></w:r></w:p></w:body></w:document>')
    # Minimal OOXML intentionally tests the standalone fallback, independently of optional python-docx.
    from ai_service.app.documents.reader import read_ooxml
    doc = read_ooxml(path,ReadDocument('a','project'),Settings())
    assert local_facts([doc])[0].value == '{"extended": 140}'


def test_no_fabricated_minimum_from_total(request_data):
    doc=ReadDocument('a','project', [TextBlock('1','75 расширенных видеоматериалов общим хронометражем не менее 175 минут 00 секунд')])
    assert not any(f.field=='min_duration_by_type' for f in local_facts([doc]))


def test_unknown_stays_null_and_contract_year_explained(request_data):
    result = combine([], request_data, [], [])
    assert result.criteria.material_count is None
    assert result.criteria.year is None
    response = contract_response(result, request_data)
    assert response.criteria.year == request_data.year
    assert any('НЕ подтверждён' in w for w in response.warnings)


def test_conflicting_scalar_does_not_choose(request_data):
    docs = [ReadDocument(str(i),'project',[TextBlock('1',f'Общее количество материалов: {n}')]) for i,n in enumerate([80,145])]
    result=combine(local_facts(docs),request_data,docs,[])
    assert result.criteria.material_count is None
    assert any('Конфликт material_count' in w for w in result.warnings)


def test_reject_invented_quote_and_number(request_data):
    doc=ReadDocument('a','project',[TextBlock('1','Общее количество материалов: 145')])
    bad_quote=Fact(field='material_count',value='145',reference=Reference(document='a',locator='1',quote='Нет в документе'))
    bad_number=Fact(field='material_count',value='999',reference=Reference(document='a',locator='1',quote=doc.blocks[0].text))
    result=combine([bad_quote,bad_number],request_data,[doc],[])
    assert result.criteria.material_count is None
    assert len(result.warnings)>=2


def test_print_and_tv_are_not_merged(request_data):
    docs=[ReadDocument('a','agreement',[TextBlock('1','Тираж газеты: 10000. Общее количество материалов: 80')]),
          ReadDocument('b','project',[TextBlock('1','75 расширенных видеоматериалов. Общее количество материалов: 145')])]
    result=combine(local_facts(docs),request_data,docs,[])
    assert result.criteria.material_count is None
    assert result.criteria.min_duration_by_type == {}
    assert any('КОНФЛИКТ ПРОЕКТОВ' in w for w in result.warnings)


def test_report_cannot_supply_requirements(request_data):
    doc=ReadDocument('a','report',[TextBlock('1','Общее количество материалов: 999')])
    assert local_facts([doc]) == []


def test_financial_table_and_source():
    doc=ReadDocument('finance','financial',tables=[[
        ['Наименование','Количество','Цена','Сумма'], ['Монтаж','3','100,10','300,30'],
        ['Звук','2','10','19'], ['Итого','','','319,31']]])
    checks=finances_from_tables(doc)
    assert [c.status for c in checks if c.name=='financial_row'] == ['passed','violation']
    total=next(c for c in checks if c.name=='financial_total')
    assert total.status == 'violation'
    assert checks[0].reference.document == 'finance'


def test_blank_financial_form_is_review():
    doc=ReadDocument('finance','financial',tables=[[['Наименование','Количество','Цена','Сумма'],['','','',''],['Итого','','','']]])
    assert all(c.status=='review' for c in finances_from_tables(doc))


def test_pdf_dependency_or_scanned_requires_review(tmp_path):
    path=tmp_path/'a.pdf'; path.write_bytes(b'bad pdf')
    with pytest.raises(ProcessingError):
        read_document(path,'a','report',Settings())


def test_report_period_and_missing_prior_payments(request_data):
    doc=ReadDocument('report','report',[TextBlock('1','Отчётный период: 11.2026')])
    req=CheckDocumentsRequest(**request_data.model_dump(),criteria=Criteria())
    checks=check_documents(req,[doc],[])
    assert next(c for c in checks if c.name=='report_period').status=='violation'
    assert next(c for c in checks if c.name=='subsidy_balance').status=='review'
