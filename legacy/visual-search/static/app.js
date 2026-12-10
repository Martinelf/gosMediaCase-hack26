'use strict';
const $ = id => document.getElementById(id);
let photo = null, previewUrl = null, result = null, history = [], busy = false, maxMb = 100;
let requestTimeoutMs = 14460000;
let cameraStream = null;
const categories = {vehicle:'Автомобиль', plant:'Растение', animal:'Животное', building:'Архитектура', art:'Искусство', product:'Товар', device:'Устройство', document:'Документ', person:'Человек', event:'Событие', other:'Изображение'};
const confidence = {low:'Низкая уверенность', medium:'Средняя уверенность', high:'Высокая уверенность'};
const basis = {visible:'Видно на изображении', source:'Сведения из источников', hypothesis:'Предположение'};
function showError(message) { $('error').textContent = message; $('error').hidden = false; }
function choose(file) {
  if (!file || busy) return;
  if (!['image/jpeg','image/png','image/webp'].includes(file.type)) return showError('Выберите JPEG, PNG или WEBP.');
  if (file.size > maxMb * 1024 * 1024) return showError(`Файл должен быть не больше ${maxMb} МБ.`);
  photo = file; history = []; result = null;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(photo); $('preview').src = previewUrl;
  $('preview').hidden = false; $('upload-hint').hidden = true; $('change').hidden = false;
  $('file-info').textContent = `${file.name} · ${(file.size/1024/1024).toFixed(2)} МБ`;
  $('analyze').disabled = false; $('error').hidden = true; $('result').hidden = true;
  $('download').hidden = true; $('empty').hidden = false; $('followup').value = '';
}
$('dropzone').addEventListener('click', () => { if (!busy) $('file').click(); });
$('dropzone').addEventListener('keydown', e => { if (['Enter',' '].includes(e.key)) { e.preventDefault(); if (!busy) $('file').click(); } });
$('change').addEventListener('click', () => $('file').click());
$('camera-button').addEventListener('click', async () => {
  if (busy) return;
  if (!navigator.mediaDevices?.getUserMedia) return $('camera').click();
  $('camera-button').disabled = true;
  try {
    cameraStream = await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:1920}},audio:false});
    $('camera-video').srcObject = cameraStream;
    $('capture').disabled = true;
    $('camera-dialog').showModal();
  } catch(e) { showError(e.name === 'NotAllowedError' ? 'Доступ к камере не разрешён. Можно загрузить готовую фотографию.' : 'Камера недоступна. Загрузите фотографию с устройства.'); stopCamera(); }
  finally { $('camera-button').disabled = false; }
});
function stopCamera() {
  if (cameraStream) cameraStream.getTracks().forEach(track=>track.stop());
  cameraStream = null; $('camera-video').srcObject = null;
  if ($('camera-dialog').open) $('camera-dialog').close();
}
$('camera-video').addEventListener('loadedmetadata',()=>{ $('capture').disabled = !$('camera-video').videoWidth; });
$('camera-close').addEventListener('click',stopCamera);
$('camera-dialog').addEventListener('cancel',e=>{ e.preventDefault(); stopCamera(); });
$('capture').addEventListener('click',()=>{
  const video=$('camera-video'); if (!video.videoWidth) return;
  const canvas=document.createElement('canvas'); canvas.width=video.videoWidth; canvas.height=video.videoHeight;
  canvas.getContext('2d').drawImage(video,0,0);
  canvas.toBlob(blob=>{ if(blob) choose(new File([blob],'camera-photo.jpg',{type:'image/jpeg'})); stopCamera(); },'image/jpeg',.92);
});
window.addEventListener('pagehide',stopCamera);
for (const id of ['file','camera']) $(id).addEventListener('change', e => choose(e.target.files[0]));
for (const event of ['dragenter','dragover']) $('dropzone').addEventListener(event, e => { e.preventDefault(); $('dropzone').classList.add('dragover'); });
for (const event of ['dragleave','drop']) $('dropzone').addEventListener(event, e => { e.preventDefault(); $('dropzone').classList.remove('dragover'); if (event === 'drop') choose(e.dataTransfer.files[0]); });
function textNode(tag, text, cls) { const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; return el; }
function listSection(id, items) { $(id).replaceChildren(...items.map(x=>textNode('li',x))); $(`${id}-section`).hidden = !items.length; }
function render(data) {
  $('title').textContent = data.title; $('category').textContent = categories[data.category] || data.category;
  $('confidence').textContent = confidence[data.confidence]; $('confidence').dataset.level = data.confidence;
  $('short').textContent = data.short_description; $('description').textContent = data.description;
  $('confidence-reason').textContent = data.confidence_reason;
  const person = data.person_name;
  $('person-name-section').hidden = !person && data.identity_basis !== 'not_identified';
  $('person-name-value').textContent = person?.name || 'Имя не установлено';
  $('person-name-basis').textContent = person ? (person.basis === 'visible_text' ? 'Основание: видимая подпись или табличка' : 'Основание: имя введено пользователем') : 'Нужна читаемая подпись на фото или имя, указанное вами.';
  $('person-name-evidence').hidden = !person?.evidence_text || person.basis !== 'visible_text';
  $('person-name-evidence').textContent = person?.evidence_text || '';
  const verification = {not_checked:'Внешняя проверка имени не выполнена', name_mentioned_in_sources:'Имя упоминается в источниках', not_found:'В полученных источниках точное имя не найдено'};
  $('person-name-verification').textContent = person ? (verification[person.verification] || '') + (person.source_ids?.length ? ` · ${person.source_ids.join(', ')}` : '') : '';
  $('person-name-explanation').textContent = person?.explanation || 'Личность по лицу не определяется.';
  const responses = data.model_responses || [];
  $('model-response-section').hidden = !responses.length;
  $('model-response-section').open = data.response_format === 'text';
  $('model-responses').replaceChildren(...responses.map(item => {
    const block = document.createElement('section');
    const label = {vision:'Анализ фотографии', synthesis:'Итоговый ответ', identity_context:'Чтение имени из подписи'}[item.stage] || 'Ответ модели';
    block.append(textNode('h4', label), textNode('pre', item.text, 'model-response-text'));
    return block;
  }));
  const attributes = Object.entries(data.attributes || {});
  $('attributes').replaceChildren(...attributes.map(([k,v])=>{ const row=document.createElement('div'); row.append(textNode('dt',k),textNode('dd',v)); return row; }));
  $('attributes-section').hidden = !attributes.length;
  $('facts').replaceChildren(...(data.facts || []).map(f=>{ const li=textNode('li',f.text); li.prepend(textNode('span',basis[f.basis] + (f.source_ids.length ? ` · ${f.source_ids.join(', ')}` : ''),'basis')); return li; }));
  $('facts-section').hidden = !data.facts?.length;
  listSection('alternatives',data.alternatives || []);
  $('ocr-text').textContent = data.recognized_text; $('ocr-section').hidden = !data.recognized_text;
  $('sources').replaceChildren(...(data.sources || []).map(s=>{
    const a=document.createElement('a'); let url;
    try { url = new URL(s.url); if (!['https:','http:'].includes(url.protocol)) return textNode('span','Недопустимый адрес источника'); } catch { return textNode('span','Недопустимый адрес источника'); }
    a.href=url.href; a.target='_blank'; a.rel='noopener noreferrer'; a.className='source';
    a.append(textNode('span',`${s.id} · ${s.title} ↗`),textNode('small',`${url.hostname} · ${s.kind === 'reverse_image' ? 'Похожее изображение' : 'Веб-поиск'}`)); return a;
  }));
  $('sources-section').hidden = !data.sources?.length;
  $('warnings').replaceChildren(...(data.warnings || []).map(w=>textNode('p',w)));
  if (data.status === 'partial') $('warnings').prepend(textNode('p','Частичный результат: часть этапов не завершилась.'));
  $('related').replaceChildren(...(data.related_questions || []).map(q=>{const b=textNode('button',q); b.type='button'; b.addEventListener('click',()=>{$('followup').value=q; ask();}); return b;}));
  $('metrics').textContent=`${(data.processing_time_ms/1000).toFixed(1)} с · ${data.provider_calls} обращений к API${data.cache_hit ? ' · из кеша' : ''}`;
  $('result').hidden = false; $('download').hidden = false;
}
async function analyze(question, refresh=false, followup=false) {
  if (!photo || busy) return;
  busy = true; $('error').hidden = true; $('empty').hidden = true; $('result').hidden = true;
  $('processing').hidden = false; $('download').hidden = true;
  for (const id of ['analyze','ask','reanalyze','change','camera-button','question','named-person','search','ocr','token','followup']) $(id).disabled = true;
  $('button-label').textContent = 'Исследуем…';
  const started=Date.now(); $('elapsed').textContent='0 с';
  const timer=setInterval(()=>{$('elapsed').textContent=`${Math.floor((Date.now()-started)/1000)} с`;},1000);
  const controller = new AbortController(); const deadline=setTimeout(()=>controller.abort(),requestTimeoutMs);
  try {
    const body = new FormData(); body.append('image',photo); body.append('question',question);
    body.append('named_person',$('named-person').value.trim()); body.append('search',$('search').value);
    body.append('ocr',$('ocr').value); body.append('refresh',String(refresh)); body.append('history',JSON.stringify(followup ? history.slice(-6) : []));
    const headers={}; const token=$('token').value; if (token) headers.Authorization=`Bearer ${token}`;
    const response=await fetch('/api/analyze',{method:'POST',body,headers,signal:controller.signal});
    const data=await response.json();
    if (!response.ok) throw new Error(data.error?.message || `Ошибка ${response.status}`);
    result=data;
    if (!followup) history=[];
    history.push({role:'user',content:(question || 'Опиши изображение').slice(0,2000)}, {role:'assistant',content:(data.response_format === 'text' ? data.model_responses?.at(-1)?.text || data.description : data.description).slice(0,2500)});
    history=history.slice(-6); render(data); $('followup').value='';
  } catch(e) { showError(e.name==='AbortError' ? 'Истекло время ожидания. Попробуйте ещё раз.' : e.message || 'Не удалось соединиться с сервисом.'); if(result) {render(result); showError(`Последний запрос не выполнен: ${e.message}. Ниже показан предыдущий ответ.`);} }
  finally {clearInterval(timer);clearTimeout(deadline);busy=false;$('processing').hidden=true;$('button-label').textContent='Исследовать фотографию'; for(const id of ['analyze','ask','reanalyze','change','camera-button','question','named-person','search','ocr','token','followup']) $(id).disabled=false;}
}
$('analysis-form').addEventListener('submit',e=>{e.preventDefault();analyze($('question').value);});
function ask() { const q=$('followup').value.trim(); if(q) analyze(q,false,true); else $('followup').focus(); }
$('ask').addEventListener('click',ask);
$('followup').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();ask();}});
$('reanalyze').addEventListener('click',()=>analyze($('question').value,true));
$('download').addEventListener('click',()=>{if(!result)return; const url=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='photo-analysis.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
fetch('/health/ready').then(r=>r.json()).then(data=>{$('connection').textContent=data.configured?'● Сервис настроен':'○ Нужна настройка API';if(data.request_timeout_seconds)requestTimeoutMs=(data.request_timeout_seconds+60)*1000;if(data.max_upload_mb){maxMb=data.max_upload_mb;$('limits').textContent=`JPEG, PNG, WEBP · до ${maxMb} МБ`;}if(!data.configured)showError(data.message);}).catch(()=>{$('connection').textContent='○ Сервис недоступен';});
