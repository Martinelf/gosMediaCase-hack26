'use strict';
const $=id=>document.getElementById(id);let selected=[],jobId=null;
const node=(tag,text,cls)=>{const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n;};
function headers(){const token=$('folder-token').value;return token?{Authorization:`Bearer ${token}`}:{}}
async function call(url,options={}){const r=await fetch(url,{...options,headers:{...headers(),...(options.headers||{})}});if(!r.ok){let d={};try{d=await r.json()}catch{}throw Error(d.error?.message||d.detail||`Ошибка ${r.status}`)}return r;}
const path=()=>`/api/folder-checks/${encodeURIComponent(jobId)}`;
let runStarted=0,stageStarted=0,stageKey='',stageName='',localEvents=[],serverEvents=[],clockTimer=null;
function formatTime(ms){const seconds=Math.floor(ms/1000);return `${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}`;}
function refreshClock(){if(runStarted)$('progress-elapsed').textContent=`Всего ${formatTime(Date.now()-runStarted)} · этап ${formatTime(Date.now()-stageStarted)}`;}
function setProgress(name,message,current,total,key=name){
 if(stageKey!==key){stageKey=key;stageStarted=Date.now();}stageName=name;$('progress-stage').textContent=name;$('folder-progress').textContent=message;
 const bar=$('progress-bar');if(Number.isFinite(current)&&Number.isFinite(total)&&total>0){bar.max=total;bar.value=Math.max(0,Math.min(current,total));$('progress-detail').textContent=`${current} из ${total}`;}else{bar.removeAttribute('value');$('progress-detail').textContent='Ожидаем завершения этапа';}refreshClock();
}
function addEvent(message){localEvents.push({time:new Date().toISOString(),message});localEvents=localEvents.slice(-50);drawEvents();}
function drawEvents(){const combined=[...localEvents,...serverEvents].sort((a,b)=>a.time.localeCompare(b.time));$('progress-events').replaceChildren(...combined.map(e=>node('li',`${new Date(e.time).toLocaleTimeString('ru-RU')} · ${e.message}`)));}
function updateServerProgress(job){
 serverEvents=job.events||[];drawEvents();const p=job.progress||{};const names={ocr:'Распознавание справки',files:'Проверка строк',file:'Проверка файла',frames:'Извлечение кадров',asr:'Распознавание речи',vision:'Анализ кадров',semantic:'Сверка темы',done:'Готово',error:'Ошибка'};
 const file=job.rows?.find(r=>r.file&&r.status==='pending')?.file||'';setProgress(names[p.stage]||'Обработка',job.phase||'Выполняется',p.current,p.total,`${p.stage}:${job.completed}:${file}`);
}
function uploadFile(file,index,total){return new Promise((resolve,reject)=>{
 const xhr=new XMLHttpRequest();xhr.open('POST',`${path()}/files?${new URLSearchParams({name:file.name})}`);xhr.setRequestHeader('Content-Type','application/octet-stream');for(const [key,value] of Object.entries(headers()))xhr.setRequestHeader(key,value);
 const key=`upload:${index}:${file.name}`;setProgress('Загрузка файлов',`Файл ${index} из ${total}: ${file.name}`,0,file.size,key);addEvent(`Загрузка ${index}/${total}: ${file.name}`);
 xhr.upload.onprogress=e=>{if(e.lengthComputable){setProgress('Загрузка файлов',`Файл ${index} из ${total}: ${file.name} · ${(e.loaded/1024/1024).toFixed(1)} / ${(e.total/1024/1024).toFixed(1)} МБ`,e.loaded,e.total,key);$('progress-detail').textContent=`${Math.round(e.loaded/e.total*100)}% текущего файла`;}};
 xhr.onload=()=>{if(xhr.status>=200&&xhr.status<300){addEvent(`Загружен: ${file.name}`);resolve();}else{let d={};try{d=JSON.parse(xhr.responseText)}catch{}reject(Error(d.error?.message||d.detail||`Ошибка загрузки ${xhr.status}`));}};xhr.onerror=()=>reject(Error('Не удалось загрузить файл: нет связи с сервером.'));xhr.send(file);
});}
function render(job){
 $('folder-results').hidden=false;$('folder-empty').hidden=true;
 const verdict=job.verdict||'yellow', labels={green:'Все сюжеты соответствуют',yellow:'Есть замечания или непроверенные сюжеты',red:'Есть несоответствия'};
 $('folder-verdict').dataset.color=verdict;$('folder-verdict').textContent=job.status==='completed'?labels[verdict]:'Проверка выполняется';
 $('folder-summary').textContent=`Проверено ${job.completed} из ${job.total||job.rows.length} строк · ${job.phase||''}`;
 $('folder-warnings').replaceChildren(...(job.warnings||[]).map(x=>node('p',x)));
 const opened=new Set(Array.from($('folder-rows').querySelectorAll('details.folder-row[open]')).map(d=>d.dataset.number));
 const rowLabels={green:'Соответствует',yellow:'Есть недочёты',red:'Не соответствует',pending:'Ожидает'};
 $('folder-rows').replaceChildren(...job.rows.map(row=>{
  const d=document.createElement('details');d.className='folder-row';const s=document.createElement('summary');const dot=node('span','','folder-dot');dot.dataset.color=row.status;
  const isShort=row.expected_seconds!=null&&row.actual_seconds!=null&&row.actual_seconds<row.expected_seconds;
  const badges=node('span','','folder-badges');if(isShort)badges.append(node('span','Хронометраж меньше','folder-badge folder-badge-warn'));badges.append(node('span',rowLabels[row.status]||row.status,`folder-badge folder-badge-${row.status}`));
  s.append(dot,node('strong',`№ ${row.number} · ${row.file||(row.status==='pending'?'ожидает проверки':'файл не найден')}`),node('span',row.theme||'Тема не распознана','folder-theme'),badges);d.append(s);
  d.dataset.number=String(row.number);d.open=opened.has(String(row.number));
  const body=node('div','','folder-detail');body.append(node('p',`Эфир: ${row.date||'—'} ${row.time||''}`),node('p',`Хронометраж: в справке ${row.duration_raw||'не распознан'}; файл ${row.actual_seconds==null?'—':row.actual_seconds.toFixed(2)+' с'}`,isShort?'folder-short':''));
  for(const item of row.details||[])body.append(node('p',item));
  for(const [model,result] of Object.entries(row.models||{})){const x=document.createElement('details');x.append(node('summary',`${model==='yandex'?'Алиса (Яндекс)':'GigaChat Pro'} · ${{match:'соответствует',mismatch:'не соответствует',uncertain:'нужна проверка'}[result.status]||result.status}`),node('p',result.reason||''));for(const warning of result.warnings||[])x.append(node('p',warning));for(const frame of result.frame_descriptions||[])x.append(node('p',`${frame.start.toFixed(1)}–${frame.end.toFixed(1)} с: ${frame.text}`));body.append(x);}
  if(row.transcription){const t=document.createElement('details');t.append(node('summary','Расшифровка речи · '+row.transcription.status),node('pre',row.transcription.text||(row.transcription.warnings||[]).join('\n')||'Текст не получен'));body.append(t);}d.append(body);return d;
 }));$('folder-extras').replaceChildren(...(job.extras?.length?[node('p','Файлы без строки в справке (не анализировались): '+job.extras.join(', '),'hint')]:[]));
}
$('folder-files').addEventListener('change',()=>{selected=Array.from($('folder-files').files);$('folder-start').disabled=!selected.length;$('folder-progress').textContent=selected.length?`Выбрано файлов: ${selected.length}`:'Выберите папку.';});
$('folder-start').onclick=async()=>{if(!selected.length)return;$('folder-start').disabled=true;$('folder-files').disabled=true;$('folder-error').hidden=true;$('progress-panel').hidden=false;runStarted=stageStarted=Date.now();stageKey='';localEvents=[];serverEvents=[];clockTimer=setInterval(refreshClock,1000);try{
 const pdfs=selected.filter(f=>f.name.toLowerCase().endsWith('.pdf'));if(pdfs.length!==1)throw Error('Выберите папку с одной эфирной справкой PDF.');
 const options={media:$('media-mode').value,models:$('model-mode').value};let r=await call('/api/folder-checks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(options)});jobId=(await r.json()).id;
 await uploadFile(pdfs[0],1,1);setProgress('Распознавание справки','Анализируем страницы и таблицы…',null,null,'ocr');addEvent('Распознавание справки начато');
 let pollingOcr=true;const ocrPoll=(async()=>{while(pollingOcr){try{const state=await(await call(path())).json();if(pollingOcr&&state.status==='preparing')updateServerProgress(state);}catch{}await new Promise(resolve=>setTimeout(resolve,1500));}})();
 let job;try{r=await call(`${path()}/prepare`,{method:'POST'});job=await r.json();}finally{pollingOcr=false;await ocrPoll;}updateServerProgress(job);render(job);
 const numbers=new Set(job.rows.map(row=>row.number));const videos=selected.filter(f=>/\.(mp4|mov|webm|mkv)$/i.test(f.name));const pairs=videos.map(f=>({file:f,match:/^0*(\d+)\.(mp4|mov|webm|mkv)$/i.exec(f.name)}));const matched=pairs.filter(p=>p.match&&numbers.has(Number(p.match[1])));const extras=pairs.filter(p=>!p.match||!numbers.has(Number(p.match[1]))).map(p=>p.file.name);
 for(let index=0;index<matched.length;index++)await uploadFile(matched[index].file,index+1,matched.length);
 r=await call(`${path()}/start`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(extras)});job=await r.json();render(job);updateServerProgress(job);
 while(job.status==='running'){await new Promise(resolve=>setTimeout(resolve,1500));job=await (await call(path())).json();render(job);updateServerProgress(job);}
 if(job.status==='failed')throw Error(job.error);setProgress('Готово','Проверка завершена.',1,1,'done');addEvent('Проверка завершена');
 }catch(e){$('folder-error').textContent=e.message;$('folder-error').hidden=false;setProgress('Ошибка','Проверка не завершена.',null,null,'error');addEvent(`Ошибка: ${e.message}`);}finally{clearInterval(clockTimer);refreshClock();$('folder-start').disabled=false;$('folder-files').disabled=false;}};
$('folder-download').onclick=async()=>{try{const blob=await(await call(`${path()}/result.json`)).blob();const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='folder-check.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}catch(e){$('folder-error').textContent=e.message;$('folder-error').hidden=false;}};
