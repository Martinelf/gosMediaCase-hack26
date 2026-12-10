'use strict';
const el = id => document.getElementById(id);
let batchId = null, polling = false;
const monthNames = ['Январь','Февраль','Март','Апрель','Май','Июнь','Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь'];
monthNames.forEach((name, index) => el('month').add(new Option(name, String(index + 1).padStart(2, '0'))));
const currentYear = new Date().getFullYear();
for (let year = currentYear + 1; year >= currentYear - 10; year--) el('year').add(new Option(String(year), String(year), false, year === currentYear));
function updatePeriod() { el('period').value = el('month').value ? `${el('year').value}-${el('month').value}` : ''; }
el('month').addEventListener('change', updatePeriod);
el('year').addEventListener('change', updatePeriod);
async function call(url, options={}) {
  const response = await fetch(url, {...options, headers:options.headers});
  if (!response.ok) {let data={}; try {data=await response.json()} catch {} throw new Error((data.error?.message || data.detail || `HTTP ${response.status}`) + (data.request_id ? ` (ID обращения: ${data.request_id})` : ''));}
  return response;
}
function showError(error) {el('error').textContent=error.message;el('error').hidden=false;}
function node(tag,text){const n=document.createElement(tag);n.textContent=text;return n;}
async function download(url,name) {try {const response=await call(url);const blob=await response.blob();const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)} catch(e){showError(e)}}
function render(data) {
  const batch=data.batch; const c=data.coverage;
  el('status').textContent=`Состояние: ${batch.execution_status}. Итог: ${data.verdict}.`;
  el('coverage').textContent=`Материалов обработано: ${c.materials_processed} из ${c.materials_total}; проверено: ${c.checked_materials}. Проверок выполнено: ${c.checks_executed} из ${c.checks_total}.`;
  el('checks').replaceChildren(); for(const check of data.checks){let d=node('div',`${check.check_id}: ${check.status}. ${check.reason}`);d.className=check.status==='error'?'error':'warnings';el('checks').append(d)}
  el('files').replaceChildren();for(const f of batch.files){let d=node('div',`${f.relative_path} — ${f.disposition !== 'ready' ? f.disposition : f.execution_status}${f.reason?' · '+f.reason:''}`);d.className='source';const m=data.media.find(x=>x.file_id===f.file_id);if(m?.transcription){for(const format of ['txt','json']){const b=node('button',` Транскрипт ${format.toUpperCase()}`);b.className='text-button';b.onclick=()=>download(`/api/batches/${batchId}/files/${f.file_id}/transcript?format=${format}`,`transcript-${f.file_id}.${format}`);d.append(b)}}el('files').append(d)}
  for (const match of data.matches || []) {
    const box=node('div', `${match.relative_path}: ${match.status}. `);
    const select=document.createElement('select');
    const empty=document.createElement('option');empty.value='';empty.textContent='Связь не подтверждена';select.append(empty);
    for (const cert of data.certificates || []) for (const row of cert.rows) {
      const option=document.createElement('option');option.value=row.row_id;
      option.textContent=`${cert.document_id} / строка ${row.row_number}: ${row.theme || ''}`;
      option.selected=match.confirmed && match.row_id===row.row_id;select.append(option);
    }
    const button=node('button','Сохранить привязку');button.disabled=batch.execution_status==='running';
    button.onclick=async()=>{button.disabled=true;try{await call(`/api/batches/${batchId}/matches`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_id:match.file_id,row_id:select.value || null})});await poll()}catch(e){showError(e);button.disabled=false}};
    box.append(select,button);el('files').append(box);
  }
  el('downloads').hidden=false;el('cancel').hidden=batch.execution_status!=='running';el('retry').hidden=batch.execution_status==='running'||(batch.execution_status!=='failed'&&!batch.files.some(f=>f.disposition==='ready'&&['failed','partial','queued'].includes(f.execution_status)));
}
async function refresh(){const r=await call(`/api/batches/${batchId}`);const data=await r.json();render(data);return data.batch.execution_status;}
async function poll(){if(polling)return;polling=true;try{while(await refresh()==='running')await new Promise(r=>setTimeout(r,1500))}catch(e){showError(e)}finally{polling=false}}
el('start').onclick=async()=>{el('error').hidden=true;el('start').disabled=true;try{
  const selected=[...Array.from(el('project').files).map(f=>[f,'project']),...Array.from(el('materials').files).map(f=>[f,'materials']),...Array.from(el('extra').files).map(f=>[f,'materials'])];
  if(!el('period').value || !selected.length)throw Error('Выберите месяц и хотя бы один файл.');
  let res=await call('/api/batches',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({period:el('period').value,complete_set:el('complete').checked})});batchId=(await res.json()).batch_id;
  for(let i=0;i<selected.length;i++){const [file,category]=selected[i];el('status').textContent=`Загрузка ${i+1} из ${selected.length}: ${file.name}`;const params=new URLSearchParams({path:file.webkitRelativePath||file.name,category});await call(`/api/batches/${batchId}/files?${params}`,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file})}
  await call(`/api/batches/${batchId}/start`,{method:'POST'});await poll();
}catch(e){showError(e);if(batchId)await refresh().catch(()=>{})}finally{el('start').disabled=false}};
el('cancel').onclick=async()=>{try{await call(`/api/batches/${batchId}/cancel`,{method:'POST'});await refresh()}catch(e){showError(e)}};
el('retry').onclick=async()=>{try{await call(`/api/batches/${batchId}/retry`,{method:'POST'});await poll()}catch(e){showError(e)}};
el('json').onclick=()=>download(`/api/batches/${batchId}/result.json`,'result.json');el('pdf').onclick=()=>download(`/api/batches/${batchId}/report.pdf`,'report.pdf');
