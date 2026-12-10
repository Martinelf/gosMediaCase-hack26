const fs=require('fs');const path=require('path');const assert=require('assert');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist=path.resolve(__dirname,'../dist');
const outputDir=process.env.TEST_OUTPUT_DIR || require('os').tmpdir();fs.mkdirSync(outputDir,{recursive:true});
const criteria={region:'Красноярский край',year:2026,material_count:145,total_duration_sec:21300,min_duration_by_type:{extended:140,news:70,thematic:660},topics:['Образование','Экономика'],references:[]};
let report=null, serial=0;
const stats=()=>({total:report?.materials.length||0,unique_total:report?.materials.length ? 2 : 0,duplicates:report?.materials.length ? 1 : 0,processed:report?.status==='completed'?report.materials.length:0,passed:report?.status==='completed'?1:0,violation:report?.status==='completed'?1:0,review:report?.status==='completed'?1:0,error:0,duration_sec:report?.status==='completed'?360:0,violations_total:report?.status==='completed'?2:0});
(async()=>{
 const browser=await chromium.launch({...(process.env.PLAYWRIGHT_CHROME_PATH ? {executablePath:process.env.PLAYWRIGHT_CHROME_PATH} : {channel:'chrome'}),headless:true,timeout:20000});
 try{
 const page=await browser.newPage({viewport:{width:1440,height:1000}}); const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const req=route.request(),u=new URL(req.url()),p=u.pathname,method=req.method();
  const json=value=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)});
  if(p==='/api/health')return json({status:'ok',ai_status:'ok',ai_mode:'mock'});
  if(p==='/api/reports'&&method==='GET')return json(report?[{...report,stats:stats()}]:[]);
  if(p==='/api/reports'&&method==='POST'){
   report={...req.postDataJSON(),id:'browser-demo',status:'draft',mode:'mock',confirmed:false,error:null,created_at:new Date().toISOString(),criteria:null,warnings:[],document_checks:[],aggregate_checks:[],batch_checks:[],batch_result:null,batch_error:null,duplicate_groups:[],monthly_plan:{material_count:null,total_duration_sec:null,confirmed:false},extraction_details:null,annual_plan:null,documents:[],materials:[]};return json({...report,stats:stats()});
  }
  if(p==='/api/reports/browser-demo'&&method==='GET')return json({...report,stats:stats()});
  if(p==='/api/reports/browser-demo/files'&&method==='POST'){
   const raw=req.postDataBuffer().toString();const kind=raw.match(/name="kind"\r\n\r\n([^\r]+)/)[1];const name=raw.match(/filename="([^"]+)"/)[1];
   const file={id:'file-'+(++serial),kind,original_name:name,size:100,title:name.split('.')[0],declared_type:'extended',status:'pending',error:null,result:null,url:'/fixture.wav'};
   report[kind==='media'?'materials':'documents'].push(file);return json(file);
  }
  if(p.endsWith('/extract')){report.criteria=criteria;report.annual_plan={year:2026,material_count:145,total_duration_sec:21300};report.monthly_plan={material_count:10,total_duration_sec:null,confirmed:false};report.extraction_details={criteria:{year:2026,monthly_schedule:{'1':{total:10}}},facts:[],warnings:[]};report.status='criteria';report.warnings=['ДЕМО: тестовые требования'];report.document_checks=[{name:'Финансовые документы',status:'review',reason:'Требуется ручная сверка'}];return json({status:'extracting'});}
  if(p.endsWith('/confirm')){report.criteria=req.postDataJSON().criteria;report.monthly_plan=req.postDataJSON().monthly_plan;report.confirmed=true;report.status='ready';return json({...report,stats:stats()});}
  if(method==='PATCH'&&p.includes('/materials/')){const f=report.materials.find(f=>p.endsWith(f.id));const v=req.postDataJSON();f.title=v.title;f.declared_type=v.declared_type;return json(f);}
  if(p.endsWith('/analyze')){
   report.status='completed';report.materials.forEach((f,i)=>{f.status=['passed','violation','review'][i];f.result={status:f.status,duration_sec:[165,65,195][i],topic:'Образование',summary:'Демонстрационное краткое содержание',transcript:[{start:0,end:9,text:'Первый фрагмент'},{start:10,end:18,text:'В Красноярске строится новая школа'}],checks:[{name:'Тематика',status:f.status,reason:'Проверка тематики',timestamp:10,quote:'В Красноярске строится новая школа',reference:{document:'Соглашение',locator:'п. 2',quote:'Образование'}}]};});report.aggregate_checks=[{name:'material_count',expected:4,actual:2,status:'violation',reason:'Месячный план не достигнут'}];report.batch_checks=[{name:'duplicates',status:'violation',reason:'Обнаружен дубликат SHA-256'}];report.batch_result={checks:[...report.aggregate_checks,...report.batch_checks]};report.duplicate_groups=[[report.materials[0],report.materials[1]]];return json({status:'analyzing'});
  }
  if(p==='/fixture.wav'){
   const b=Buffer.alloc(44+8000*2*30);b.write('RIFF');b.writeUInt32LE(b.length-8,4);b.write('WAVEfmt ',8);b.writeUInt32LE(16,16);b.writeUInt16LE(1,20);b.writeUInt16LE(1,22);b.writeUInt32LE(8000,24);b.writeUInt32LE(16000,28);b.writeUInt16LE(2,32);b.writeUInt16LE(16,34);b.write('data',36);b.writeUInt32LE(b.length-44,40);
   const range=req.headers()['range']; if(range){const m=range.match(/bytes=(\d+)-(\d*)/);const start=+m[1],end=m[2]?+m[2]:b.length-1;return route.fulfill({status:206,contentType:'audio/wav',headers:{'Accept-Ranges':'bytes','Content-Range':`bytes ${start}-${end}/${b.length}`},body:b.subarray(start,end+1)});}
   return route.fulfill({status:200,contentType:'audio/wav',headers:{'Accept-Ranges':'bytes'},body:b});
  }
  if(p.startsWith('/api/'))throw Error('Unhandled fixture request '+method+' '+p);
  const file=path.join(dist,p==='/'?'index.html':p);const mime=file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html';
  return route.fulfill({status:200,contentType:mime,body:fs.readFileSync(file)});
 });
 await page.goto('http://mediacontrol.test/');
 await page.getByRole('heading',{name:'Реестр проверок',exact:true}).waitFor();
 await page.getByRole('link',{name:'Создать проверку',exact:true}).click();
 await page.getByLabel('Название организации').fill('Редакция браузерного теста');await page.getByLabel('Название проекта').fill('Проект развития края');await page.getByRole('button',{name:'Продолжить'}).click();
 await page.getByRole('heading',{name:'Документы для проверки'}).waitFor();
 const inputs=page.locator('.document-box input[type=file]');
 for(let i=0;i<4;i++){await inputs.nth(i).setInputFiles({name:['regulation','agreement','project','report'][i]+'.txt',mimeType:'text/plain',buffer:Buffer.from('demo')});await page.locator('.uploaded-file').nth(i).waitFor();}
 await page.getByRole('button',{name:'Извлечь требования'}).click();await page.getByRole('heading',{name:'Извлечённые требования'}).waitFor();
 assert.equal(await page.getByLabel('Годовой план, материалов').inputValue(),'145');await page.getByLabel('План месяца, материалов').fill('4');await page.getByRole('checkbox').check();await page.getByRole('button',{name:'Подтвердить требования'}).click();
 await page.getByRole('heading',{name:'Медиаматериалы',exact:true}).waitFor();
 assert.equal(report.criteria.material_count,145);assert.equal(report.monthly_plan.material_count,4);assert(report.monthly_plan.confirmed);
 await page.locator('.drop-zone input[type=file]').setInputFiles(['school','roads','interview'].map(name=>({name:name+'.wav',mimeType:'audio/wav',buffer:Buffer.from('demo')})));
 await page.locator('.media-row').nth(2).waitFor();
 await page.getByLabel('Название school.wav',{exact:true}).fill('Школа после редактирования');
 await page.waitForFunction(()=>document.querySelector('.form-actions .primary')?.disabled===true);
 await page.getByRole('button',{name:'Сохранить',exact:true}).first().click();
 await page.getByRole('button',{name:'Начать проверку'}).click();await page.getByRole('heading',{name:'Результаты проверки'}).waitFor();await page.getByRole('heading',{name:'Обнаружены дубликаты'}).waitFor();
 assert.equal(report.materials[0].title,'Школа после редактирования');
 await page.getByLabel('Фильтр по статусу').selectOption('violation');assert.equal(await page.locator('tbody tr').count(),1);
 await page.getByLabel('Фильтр по статусу').selectOption('all');
 await page.screenshot({path:path.join(outputDir,'mediacontrol-results-desktop.png'),fullPage:true});
 await page.getByRole('link',{name:'Школа после редактирования',exact:true}).click();await page.getByRole('heading',{name:'Полная расшифровка'}).waitFor();
 await page.waitForFunction(()=>document.querySelector('audio')?.readyState>=2);
 await page.getByRole('button',{name:'00:10 В Красноярске строится новая школа',exact:true}).click();
 console.log('Audio after seek:',await page.locator('audio').evaluate(el=>({currentTime:el.currentTime,duration:el.duration,readyState:el.readyState,seekable:el.seekable.length,error:el.error?.message})));
 await page.waitForFunction(()=>document.querySelector('audio')?.currentTime>=10,null,{timeout:5000});
 await page.getByRole('button',{name:/«В Красноярске строится новая школа»/}).click();
 await page.screenshot({path:path.join(outputDir,'mediacontrol-material-desktop.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(outputDir,'mediacontrol-material-mobile.png'),fullPage:true});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
 await page.getByRole('link',{name:'К результатам проверки'}).click();await page.getByRole('heading',{name:'Результаты проверки'}).waitFor();
 assert((await page.getByRole('link',{name:'Скачать заключение PDF'}).getAttribute('href')).endsWith('/conclusion.pdf'));
 assert.deepEqual(errors,[]);console.log('PASS: browser fixture workflow, uploads, edited criteria, dirty save guard, filtering, transcript/quote seeking, mobile width and PDF link; no browser JS errors.');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
