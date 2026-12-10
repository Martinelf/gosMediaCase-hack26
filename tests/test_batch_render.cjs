const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Element {
  constructor(tag='div') { this.tagName=tag;this.children=[];this.value='';this.hidden=false;this.events={}; }
  append(...children) { this.children.push(...children); }
  add(child) { this.children.push(child); }
  addEventListener(name, callback) { this.events[name]=callback; }
  replaceChildren(...children) { this.children=children; }
  set innerHTML(_) { throw Error('Untrusted content must use textContent'); }
}
const elements=new Map();
const document={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id)},createElement(tag){return new Element(tag)}};
const context=vm.createContext({document,Option:function(text,value){this.textContent=text;this.value=value},Date,fetch:()=>new Promise(()=>{}),console});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/batch.js'),'utf8'),context);
const hostile='<img src=x onerror=alert(1)>';
context.data={batch:{execution_status:'completed',files:[{file_id:'f',relative_path:hostile,execution_status:'completed',disposition:'ready'}]},
  verdict:'needs_review',coverage:{materials_total:1,materials_processed:1,checked_materials:0,checks_total:1,checks_executed:1},
  checks:[{check_id:'material_match',status:'needs_review',reason:hostile}],media:[{file_id:'f',transcription:{text:'Full transcript'}}],
  matches:[{file_id:'f',relative_path:hostile,status:'suggested',confirmed:false,candidates:[{row_id:'c:1',score:0.9}]}],
  certificates:[{document_id:'c',rows:[{row_id:'c:1',row_number:1,theme:hostile}]}]};
vm.runInContext('render(data)',context);
assert(document.getElementById('checks').children[0].textContent.includes(hostile));
assert.equal(document.getElementById('retry').hidden,true);
const binding=document.getElementById('files').children[1];
assert.equal(binding.children[0].children[0].value,'');
assert.equal(binding.children[0].children[1].selected,false);
assert.equal(binding.children[1].disabled,false);
context.data.batch.execution_status='running';
vm.runInContext('render(data)',context);
assert.equal(document.getElementById('files').children[1].children[1].disabled,true);
assert.equal(document.getElementById('cancel').hidden,false);
console.log('Batch render: passed (canonical checks, safe text, explicit binding confirmation, running controls).');
