 'use strict';
const v = id => document.getElementById(id);
let videoFile = null, videoUrl = null, videoResult = null, videoBusy = false, videoJob = null;
let videoController = null, videoMaxMb = 1024, videoMaxDuration = 600, videoTimeout = 14460000;
function videoError(text) { v('video-error').textContent=text; v('video-error').hidden=false; }
function vn(tag, text, cls) { const el=document.createElement(tag); el.textContent=text; if(cls)el.className=cls; return el; }
function videoHeaders() { const token=v('video-token').value; return token ? {Authorization:`Bearer ${token}`} : {}; }
async function videoJson(response) { const data=await response.json(); if(!response.ok)throw new Error(data.error?.message || `Ошибка ${response.status}`); return data; }
function renderVideo(data) {
  videoResult=data;
  v('video-warnings').replaceChildren(...(data.warnings || []).map(x=>vn('p',x)));
  if(data.status==='partial')v('video-warnings').prepend(vn('p','Частичный результат: проверьте предупреждения у интервалов.'));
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
  v('video-result').hidden=false;v('video-empty').hidden=true;
}
v('video-file').addEventListener('change',()=>{
  if(videoBusy)return;
  const file=v('video-file').files[0];if(!file)return;
  if(!/\.(mp4|mov|webm|mkv)$/i.test(file.name))return videoError('Выберите MP4, MOV, WEBM или MKV.');
  if(file.size>videoMaxMb*1024*1024)return videoError(`Видео должно быть не больше ${videoMaxMb} МБ.`);
  videoFile=file;videoResult=null;videoJob=null;
  if(videoUrl)URL.revokeObjectURL(videoUrl);
  videoUrl=URL.createObjectURL(file);v('video-preview').src=videoUrl;v('video-preview').hidden=false;
  v('video-analyze').disabled=false;v('video-error').hidden=true;v('video-result').hidden=true;v('video-empty').hidden=false;
  v('video-file-info').textContent=`${file.name} · ${(file.size/1024/1024).toFixed(1)} МБ`;
});
v('video-preview').addEventListener('loadedmetadata',()=>{
  if(v('video-preview').duration>videoMaxDuration+.01){v('video-analyze').disabled=true;videoError('Видео должно быть не длиннее 10 минут.');}
});
async function analyzeVideo(){
  if(!videoFile || videoBusy)return;
  videoBusy=true;videoJob=null;v('video-analyze').disabled=true;v('video-file').disabled=true;v('video-token').disabled=true;
  v('video-error').hidden=true;v('video-result').hidden=true;v('video-empty').hidden=true;v('video-processing').hidden=false;v('video-cancel').hidden=false;
  v('video-phase').textContent='Загружаем видео…';v('video-progress-text').textContent='';v('video-progress').removeAttribute('value');
  videoController=new AbortController();const timer=setTimeout(()=>videoController.abort(),videoTimeout);
  const signal=videoController.signal;
  try{
    const types=['video/mp4','video/quicktime','video/webm','video/x-matroska'];
    let job=await videoJson(await fetch('/api/videos',{method:'POST',headers:{...videoHeaders(),'Content-Type':types.includes(videoFile.type)?videoFile.type:'application/octet-stream'},body:videoFile,signal}));
    videoJob=job.job_id;
    while(['queued','preparing','analyzing'].includes(job.status)){
      v('video-phase').textContent={queued:'Ожидаем обработчик…',preparing:'Выбираем сцены и кадры…',analyzing:'Описываем видеоряд…'}[job.status];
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
    v('video-analyze').disabled=!videoFile || v('video-preview').duration>videoMaxDuration+.01;v('video-file').disabled=false;v('video-token').disabled=false;
  }
}
v('video-analyze').addEventListener('click',analyzeVideo);
v('video-cancel').addEventListener('click',()=>videoController?.abort());
function downloadVideo(type){
  if(!videoResult)return;const json=type==='json';
  const url=URL.createObjectURL(new Blob([json?JSON.stringify(videoResult,null,2):videoResult.description],{type:json?'application/json':'text/markdown;charset=utf-8'}));
  const a=document.createElement('a');a.href=url;a.download=json?'video-description.json':'video-description.md';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
v('video-download-text').addEventListener('click',()=>downloadVideo('text'));v('video-download-json').addEventListener('click',()=>downloadVideo('json'));
window.addEventListener('pagehide',()=>{if(videoBusy && videoJob)fetch(`/api/videos/${encodeURIComponent(videoJob)}`,{method:'DELETE',headers:videoHeaders(),keepalive:true}).catch(()=>{});videoController?.abort();if(videoUrl)URL.revokeObjectURL(videoUrl);});
fetch('/health/ready').then(r=>r.json()).then(data=>{
  videoMaxMb=data.video_max_upload_mb || videoMaxMb;videoMaxDuration=data.video_max_duration_seconds || videoMaxDuration;
  videoTimeout=(data.request_timeout_seconds+60)*1000 || videoTimeout;
  v('video-file-info').textContent=`До ${Math.floor(videoMaxDuration/60)} минут · до ${videoMaxMb} МБ`;
  v('video-connection').textContent=!data.video_available?'○ Нужен FFmpeg':data.configured?'● Сервис настроен':'○ Нужен API-ключ';
  if(!data.video_available)videoError('Для обработки видео на сервере нужны FFmpeg и ffprobe.');
}).catch(()=>{v('video-connection').textContent='○ Сервис недоступен';});
