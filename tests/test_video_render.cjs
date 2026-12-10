const assert=require('node:assert/strict');
const fs=require('node:fs');const path=require('node:path');const vm=require('node:vm');
class Element {
  constructor(tag='div'){this.tagName=tag;this.children=[];this.textContent='';this.hidden=false;this.events={};this.disabled=false;}
  addEventListener(event,fn){this.events[event]=fn;}
  replaceChildren(...children){this.children=children;}
  append(...children){this.children.push(...children);}
  prepend(...children){this.children.unshift(...children);}
  focus(){this.focused=true;}
  set innerHTML(_){throw new Error('Untrusted model text must use textContent');}
}
const elements=new Map();const document={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},createElement(tag){return new Element(tag);}};
const context=vm.createContext({document,window:{addEventListener(){}},fetch:()=>new Promise(()=>{}),console});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/video.js'),'utf8'),context);
const text='<img src=x onerror=alert(1)>\n'+ 'Полное описание. '.repeat(1000);
const transcriptText='<img src=x onerror=alert(1)>\n'+ 'Повтор. Повтор.\n'.repeat(6000)+'КОНЕЦ ПОЛНОЙ РАСШИФРОВКИ';
context.data={status:'partial',duration_seconds:45,sampled_frames:9,scene_changes:2,provider_calls:2,processing_time_ms:1000,
  warnings:['Нет аудио'],segments:[{start:'00:00',end:'00:20',start_seconds:0,description:text,warning:'Непроверенный ответ',raw_response:text},
  {start:'00:20',end:'00:45',start_seconds:20,description:'В кадре помещение.',raw_response:'{ raw original }'}],
  transcription:{status:'success',model:'v3_e2e_ctc',device:'cpu',cached:false,processing_time_ms:1200,warnings:['Таймкоды — границы окон.'],
    text:transcriptText,timeline:'[00:00–00:10] Проверка связи.',
    segments:[{start:'00:00',end:'00:10',start_seconds:0,end_seconds:10,text:'Проверка связи.'}]},
  files:{description_md:'/api/videos/x/description?format=md',transcript_txt:'/api/videos/x/transcript?format=txt'}};
vm.runInContext('renderVideo(data)',context);
const segments=document.getElementById('video-segments').children;
assert.equal(segments.length,2);assert.equal(segments[0].children[1].textContent,text);
assert.equal(segments[0].children[1].children.length,0);
segments[1].children[0].events.click();assert.equal(document.getElementById('video-preview').currentTime,20);
assert.equal(document.getElementById('video-result').hidden,false);
assert.equal(segments[1].children[2].children[1].textContent,'{ raw original }');
// Транскрипт — отдельный блок и отдельные файлы, речь не подмешивается в описание.
assert.equal(document.getElementById('video-transcript').hidden,false);
assert.equal(document.getElementById('video-transcript-text').textContent,transcriptText);
assert.equal(document.getElementById('video-transcript-text').children.length,0);
assert.equal(document.getElementById('video-transcript-timeline').textContent,'[00:00–00:10] Проверка связи.');
assert.equal(document.getElementById('video-transcript-timecodes').hidden,false);
assert.match(document.getElementById('video-transcript-meta').textContent,/v3_e2e_ctc/);
assert.equal(document.getElementById('video-download-transcript').disabled,false);
assert.equal(document.getElementById('video-download-transcript-json').disabled,false);
context.data={...context.data,segments:[],
  transcription:{status:'no_audio',segments:[],text:'',timeline:'',warnings:['В видео нет аудиодорожки: расшифровывать нечего.']}};
vm.runInContext('renderVideo(data)',context);
assert.equal(document.getElementById('video-segments').children.length,0);
assert.equal(document.getElementById('video-transcript-text').textContent,'');
assert.equal(document.getElementById('video-transcript-timeline').textContent,'');
assert.equal(document.getElementById('video-transcript-timecodes').hidden,true);
assert.equal(document.getElementById('video-download-transcript').disabled,true);
assert.equal(document.getElementById('video-transcript-meta').textContent,'Расшифровки речи нет');
console.log('Video render: passed (timecodes, seek, untruncated safe text, raw fallback, transcript block and reset).');
