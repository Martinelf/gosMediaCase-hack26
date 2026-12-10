 'use strict';
const v = id => document.getElementById(id);
let videoFile = null, videoUrl = null, videoResult = null, videoBusy = false, videoJob = null;
let videoController = null, videoMaxMb = 1024, videoMaxDuration = 600, videoTimeout = 14460000;
let sberConfigured = false, compareBusy = false;
function videoError(text) { v('video-error').textContent=text; v('video-error').hidden=false; }
function vn(tag, text, cls) { const el=document.createElement(tag); el.textContent=text; if(cls)el.className=cls; return el; }
function videoHeaders() { const token=v('video-token').value; return token ? {Authorization:`Bearer ${token}`} : {}; }
async function videoJson(response) { const data=await response.json(); if(!response.ok)throw new Error(data.error?.message || `Ошибка ${response.status}`); return data; }
function renderTranscript(transcription) {
  const block=v('video-transcript');
  if(!transcription){ block.hidden=true; return; }
  block.hidden=false;
  v('video-transcript-warnings').replaceChildren(...(transcription.warnings || []).map(x=>vn('p',x)));
  const ready=transcription.status==='success';
  if(ready){
    v('video-transcript-meta').textContent=`${transcription.segments.length} фрагментов · ${transcription.model || 'GigaAM'} · ${transcription.device || 'cpu'}${transcription.cached ? ' · из кеша' : ''} · ${(transcription.processing_time_ms/1000).toFixed(1)} с`;
    v('video-transcript-text').textContent=transcription.text || transcription.timeline;
    v('video-transcript-timeline').textContent=transcription.timeline || '';
    v('video-transcript-timecodes').hidden=!transcription.timeline;
  } else {
    v('video-transcript-meta').textContent='Расшифровки речи нет';
    v('video-transcript-text').textContent='';
    v('video-transcript-timeline').textContent='';
    v('video-transcript-timecodes').hidden=true;
  }
  v('video-download-transcript').disabled=!ready;
  v('video-download-transcript-json').disabled=!ready;
}
function renderVideo(data) {
  videoResult=data;
  v('video-warnings').replaceChildren(...(data.warnings || []).map(x=>vn('p',x)));
  if(data.status==='partial')v('video-warnings').prepend(vn('p','Частичный результат: проверьте предупреждения у интервалов и транскрипта.'));
  v('video-metrics').textContent=`${data.duration_seconds.toFixed(1)} с видео · ${data.sampled_frames} кадров · ${data.scene_changes} смен сцен · ${data.provider_calls} вызовов API · обработка ${(data.processing_time_ms/1000).toFixed(1)} с`;
  v('video-segments').replaceChildren(...data.segments.map(segment=>{
    const block=vn('section','', 'video-segment');
    const seek=vn('button',`${segment.start}–${segment.end}`, 'text-button video-time');
    seek.type='button';seek.addEventListener('click',()=>{v('video-preview').currentTime=segment.start_seconds;v('video-preview').focus();});
    block.append(seek,vn('p',segment.description,'description'));
    if(segment.warning)block.append(vn('p',segment.warning,'hint'));
    if(segment.raw_response && segment.raw_response!==segment.description){
      const details=vn('details','');details.append(vn('summary','Полный ответ модели'),vn('pre',segment.raw_response,'model-response-text'));block.append(details);
    }
    return block;
  }));
  renderTranscript(data.transcription);
  v('video-result').hidden=false;v('video-empty').hidden=true;}
function renderComparisons(rows) {
  const section=v('model-comparison');
  if(!rows?.length){section.hidden=true;return;}
  v('video-empty').hidden=true;
  const comparisonId=rows[0].comparison_id;
  const run=rows.filter(row=>row.comparison_id===comparisonId);
  v('comparison-meta').textContent=`${run[0].video_name} · ${run[0].created_at} · ${new Set(run.map(row=>row.interval_index)).size} интервалов · сохранено локально`;
  v('comparison-rows').replaceChildren(...run.map(row=>{
    const tr=document.createElement('tr');
    const interval=`${row.start_seconds.toFixed(2)}–${row.end_seconds.toFixed(2)} с`;
    const cells=[interval,row.model_name,row.status==='success'?'Готово':row.status==='unsupported'?'Vision не заявлен':'Ошибка',
      row.duration_ms==null?'—':`${(row.duration_ms/1000).toFixed(1)} с`,
      `${row.input_tokens??'—'} / ${row.output_tokens??'—'}`];
    for(const text of cells)tr.append(vn('td',text));
    const output=vn('td','');
    output.append(vn('pre',row.response||row.error||'Нет ответа','model-response-text'));
    tr.append(output);return tr;
  }));
  section.hidden=false;
}
async function compareSber() {
  if(!videoFile || !sberConfigured || compareBusy || videoBusy)return;
  compareBusy=true;v('compare-sber').disabled=true;v('video-file').disabled=true;v('video-analyze').disabled=true;
  v('compare-status').textContent='Выбираем те же кадры и отправляем запросы четырём моделям. Это может занять несколько минут…';
  try{
    const url=`/api/model-comparisons?${new URLSearchParams({name:videoFile.name})}`;
    const types=['video/mp4','video/quicktime','video/webm','video/x-matroska'];
    const response=await fetch(url,{method:'POST',headers:{...videoHeaders(),'Content-Type':types.includes(videoFile.type)?videoFile.type:'application/octet-stream'},body:videoFile});
    const data=await videoJson(response);
    renderComparisons(data.results);
    const failed=data.results.filter(row=>row.status==='error').length;
    const unsupported=data.results.filter(row=>row.status==='unsupported').length;
    v('compare-status').textContent=`Сравнение завершено: ${data.intervals} интервалов, ${failed} ошибок, ${unsupported} моделей без заявленного Vision.`;
  }catch(error){v('compare-status').textContent=error.message;}
  finally{
    compareBusy=false;v('video-file').disabled=false;v('video-analyze').disabled=!videoFile || v('video-preview').duration>videoMaxDuration+.01;
    v('compare-sber').disabled=!videoFile || !sberConfigured;
  }
}
v('video-file').addEventListener('change',()=>{
  if(videoBusy||compareBusy)return;
  const file=v('video-file').files[0];if(!file)return;
  if(!/\.(mp4|mov|webm|mkv)$/i.test(file.name))return videoError('Выберите MP4, MOV, WEBM или MKV.');
  if(file.size>videoMaxMb*1024*1024)return videoError(`Видео должно быть не больше ${videoMaxMb} МБ.`);
  videoFile=file;videoResult=null;videoJob=null;v('compare-status').textContent='';
  if(videoUrl)URL.revokeObjectURL(videoUrl);
  videoUrl=URL.createObjectURL(file);v('video-preview').src=videoUrl;v('video-preview').hidden=false;
  v('video-analyze').disabled=false;v('compare-sber').disabled=!sberConfigured;v('video-error').hidden=true;v('video-result').hidden=true;v('video-empty').hidden=false;v('model-comparison').hidden=true;
  v('video-file-info').textContent=`${file.name} · ${(file.size/1024/1024).toFixed(1)} МБ`;
});
v('video-preview').addEventListener('loadedmetadata',()=>{
  if(v('video-preview').duration>videoMaxDuration+.01){v('video-analyze').disabled=true;v('compare-sber').disabled=true;videoError('Видео должно быть не длиннее 10 минут.');}
});
async function analyzeVideo(){
  if(!videoFile || videoBusy)return;
  videoBusy=true;videoJob=null;v('video-analyze').disabled=true;v('compare-sber').disabled=true;v('video-file').disabled=true;v('video-token').disabled=true;
  v('video-error').hidden=true;v('video-result').hidden=true;v('video-empty').hidden=true;v('video-processing').hidden=false;v('video-cancel').hidden=false;
  v('video-phase').textContent='Загружаем видео…';v('video-progress-text').textContent='';v('video-progress').removeAttribute('value');
  videoController=new AbortController();const timer=setTimeout(()=>videoController.abort(),videoTimeout);
  const signal=videoController.signal;
  try{
    const types=['video/mp4','video/quicktime','video/webm','video/x-matroska'];
    let job=await videoJson(await fetch('/api/videos',{method:'POST',headers:{...videoHeaders(),'Content-Type':types.includes(videoFile.type)?videoFile.type:'application/octet-stream'},body:videoFile,signal}));
    videoJob=job.job_id;
    while(['queued','preparing','analyzing'].includes(job.status)){
      v('video-phase').textContent={queued:'Ожидаем обработчик…',preparing:'Выбираем сцены и кадры…',analyzing:'Описываем видеоряд и расшифровываем речь…'}[job.status];
      v('video-progress-text').textContent=`${job.elapsed_seconds.toFixed(0)} с · готово ${job.completed_segments} из ${job.total_segments || '…'} интервалов`;
      if(job.total_segments){v('video-progress').max=job.total_segments;v('video-progress').value=job.completed_segments;}
      if(signal.aborted)throw new DOMException('Обработка остановлена','AbortError');
      await new Promise(resolve=>setTimeout(resolve,1000));
      job=await videoJson(await fetch(`/api/videos/${encodeURIComponent(videoJob)}`,{headers:videoHeaders(),signal}));
    }
    if(job.result)renderVideo(job.result);
    else throw new Error(job.error?.message || 'Не удалось получить описание.');
  }catch(error){
    if(signal.aborted && videoJob){try{await fetch(`/api/videos/${encodeURIComponent(videoJob)}`,{method:'DELETE',headers:videoHeaders()});}catch{}}
    videoError(error.name==='AbortError'?'Обработка остановлена или истекло время ожидания.':error.message);
  }finally{
    clearTimeout(timer);videoBusy=false;videoController=null;v('video-processing').hidden=true;v('video-cancel').hidden=true;
    v('video-analyze').disabled=!videoFile || v('video-preview').duration>videoMaxDuration+.01;v('compare-sber').disabled=!videoFile || !sberConfigured;v('video-file').disabled=false;v('video-token').disabled=false;
  }
}
v('video-analyze').addEventListener('click',analyzeVideo);
v('compare-sber').addEventListener('click',compareSber);
v('video-cancel').addEventListener('click',()=>videoController?.abort());
async function downloadVideo(key, fallbackName){
  const url=videoResult?.files?.[key];
  if(!url)return videoError('Файл результата недоступен.');
  try{
    const response=await fetch(url,{headers:videoHeaders()});
    if(!response.ok)throw new Error();
    const blob=await response.blob();
    const match=/filename="([^"]+)"/.exec(response.headers.get('content-disposition') || '');
    const link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download=match?match[1]:fallbackName;link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }catch{ videoError('Не удалось скачать файл результата.'); }
}
v('video-download-text').addEventListener('click',()=>downloadVideo('description_md','video-description.md'));
v('video-download-json').addEventListener('click',()=>downloadVideo('description_json','video-description.json'));
v('video-download-transcript').addEventListener('click',()=>downloadVideo('transcript_txt','video-transcript.txt'));
v('video-download-transcript-json').addEventListener('click',()=>downloadVideo('transcript_json','video-transcript.json'));
window.addEventListener('pagehide',()=>{if(videoBusy && videoJob)fetch(`/api/videos/${encodeURIComponent(videoJob)}`,{method:'DELETE',headers:videoHeaders(),keepalive:true}).catch(()=>{});videoController?.abort();if(videoUrl)URL.revokeObjectURL(videoUrl);});
fetch('/health/ready').then(r=>r.json()).then(data=>{
  videoMaxMb=data.video_max_upload_mb || videoMaxMb;videoMaxDuration=data.video_max_duration_seconds || videoMaxDuration;
  videoTimeout=(data.request_timeout_seconds+60)*1000 || videoTimeout;
  sberConfigured=Boolean(data.sber_configured);
  v('compare-sber').disabled=!videoFile || !sberConfigured;
  v('compare-sber').title=sberConfigured?'':'Добавьте SBER_AUTH_KEY в .env';
  v('video-file-info').textContent=`До ${Math.floor(videoMaxDuration/60)} минут · до ${videoMaxMb} МБ`;
  v('video-connection').textContent=!data.video_available?'○ Нужен FFmpeg':!data.configured?'○ Нужен API-ключ':data.transcription_enabled===false?'● Без расшифровки речи':'● Сервис настроен';
  if(!data.video_available)videoError('Для обработки видео на сервере нужны FFmpeg и ffprobe.');
  fetch('/api/model-comparisons',{headers:videoHeaders()}).then(r=>r.json()).then(data=>renderComparisons(data.results));
}).catch(()=>{v('video-connection').textContent='○ Сервис недоступен';});
