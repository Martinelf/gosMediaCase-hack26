const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Element {
  constructor(tag='div') { this.tagName=tag; this.children=[]; this.dataset={}; this.hidden=false; this.open=false; this.textContent=''; }
  addEventListener() {}
  replaceChildren(...children) { this.children=children; }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  set innerHTML(_) { throw new Error('Model text must never use innerHTML'); }
}
const elements = new Map();
const document = {
  getElementById(id) { if (!elements.has(id)) elements.set(id,new Element()); return elements.get(id); },
  createElement(tag) { return new Element(tag); }
};
const context = vm.createContext({document, window:{addEventListener() {}},
  fetch:()=>new Promise(()=>{}), URL, console});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8'),context);
const text='<img src=x onerror=alert(1)>\n'+ 'Ответ модели. '.repeat(2000);
const data={title:'Ответ модели', category:'other', confidence:'low',short_description:'',description:'',
  confidence_reason:'',status:'partial',response_format:'text',model_responses:[{stage:'vision',text}],
  processing_time_ms:1234,provider_calls:1};
context.data=data;
vm.runInContext('render(data)',context);
const section=document.getElementById('model-response-section');
assert.equal(section.hidden,false);
assert.equal(section.open,true);
const pre=document.getElementById('model-responses').children[0].children[1];
assert.equal(pre.tagName,'pre');
assert.equal(pre.textContent,text);
assert.equal(pre.children.length,0);
context.data={...data,response_format:'structured',model_responses:[]};
vm.runInContext('render(data)',context);
assert.equal(section.hidden,true);
assert.equal(section.open,false);
console.log('Full response render: passed (no truncation or HTML execution; state resets).');

context.data={...data,response_format:'structured',model_responses:[],identity_basis:'visible_text',person_name:{
  name:'Михаил Котюков',basis:'visible_text',evidence_text:'<script>Михаил Котюков</script>',
  verification:'name_mentioned_in_sources',source_ids:['s1'],explanation:'Имя в подписи; связь фото с источником не подтверждена.'}};
vm.runInContext('render(data)',context);
assert.equal(document.getElementById('person-name-section').hidden,false);
assert.equal(document.getElementById('person-name-value').textContent,'Михаил Котюков');
assert.equal(document.getElementById('person-name-evidence').textContent,'<script>Михаил Котюков</script>');
assert.equal(document.getElementById('person-name-evidence').hidden,false);
assert.ok(document.getElementById('person-name-verification').textContent.includes('s1'));
context.data={...data,identity_basis:'not_identified',person_name:null};
vm.runInContext('render(data)',context);
assert.equal(document.getElementById('person-name-value').textContent,'Имя не установлено');
assert.equal(document.getElementById('person-name-evidence').textContent,'');
assert.equal(document.getElementById('person-name-evidence').hidden,true);
context.data={...data,identity_basis:'not_applicable',person_name:null};
vm.runInContext('render(data)',context);
assert.equal(document.getElementById('person-name-section').hidden,true);
console.log('Person context render: passed (basis, quote, source refs, no HTML, state resets).');
