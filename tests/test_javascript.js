// Простые тесты без браузера и сети. Входные данные только демонстрационные.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const crypto = require('node:crypto');
const test = require('node:test');
const path = require('node:path');
const root = path.join(__dirname,'..');
const source = file => fs.readFileSync(path.join(root, file),'utf8');

test('Скрипт демо, сводка, фильтры и выгрузка', async () => {
  const html = source('.demo/out/report.html');
  const script = html.split('<script>')[1].split('</script>')[0];
  const digest = crypto.createHash('sha256').update(script).digest('base64');
  assert.ok(html.includes("script-src 'sha256-" + digest + "'"));
  const empty = () => {};
  const element = () => ({
    addEventListener:empty, setAttribute:empty, replaceChildren:empty, appendChild:empty,
    querySelectorAll:() => [], closest:() => ({}), style:{}
  });
  const ids = new Map([...html.matchAll(/id="([a-z-]+)"/g)].map(m => [m[1],element()]));
  ids.get('exp-from').value = '2026-11-30';
  ids.get('exp-to').value = '2026-12-06';
  const scope = vm.createContext({
    document:{getElementById:k => ids.get(k), querySelectorAll:() => [], createElementNS:element},
    matchMedia:element, MutationObserver:class {observe() {}},
    getComputedStyle:() => ({getPropertyValue:()=>''})
  });
  const run = code => vm.runInContext(code,scope);
  run(script);
  assert.ok(ids.get('kpis').innerHTML.includes('25,5 ч'));
  assert.equal(run('plan().filter(e=>!e.reason).length'),1);
  const table = ids.get('approval-rows');
  assert.match(table.innerHTML, /Уже списано/);
  assert.match(table.innerHTML, /Списано частично/);
  assert.match(table.innerHTML, /разница 2 ч/);
  assert.match(table.innerHTML, /2 декабря/);
  assert.match(ids.get('review-stats').innerHTML,/10,5 ч/);
  assert.equal(run("rowText(review.rows[0],'ref')"),'DEMO-1');
  assert.equal(run("rowText(review.rows[0],'hours')"),'8');
  assert.equal(run("rowText(review.rows[0],'date')"),'2026-11-30');
  const fallback = ids.get('approval-message');
  fallback.focus=empty;
  fallback.select=()=>{fallback.selected=true};
  await run("copyReview(rowText(review.rows[0],'comment'),'ок')");
  assert.equal(fallback.hidden,false);
  assert.equal(fallback.selected,true);
  assert.equal(fallback.value,run("review.rows[0].comment"));
  let copied;
  scope.navigator={clipboard:{writeText:value=>{copied=value}}};
  await run("copyReview(rowText(review.rows[0],'ref'),'ок')");
  assert.equal(copied,'DEMO-1');
  assert.equal(fallback.hidden,true);
  assert.equal(run("rowText(review.rows[0],'comment')"),run('review.rows[0].comment'));
  assert.match(run("rowText(review.rows[0],'full')"),/2026-11-30 · DEMO-1 · 8 ч/);
  run("reviewFilter='ready';renderApproval()");
  assert.doesNotMatch(table.innerHTML, /Уже списано|Списано частично|2 декабря/);
  run("reviewFilter='busy';renderApproval()");
  assert.match(table.innerHTML, /2 декабря/);
  assert.doesNotMatch(table.innerHTML, /3 декабря/);
  run("reviewFilter='all';selectedRows.add(1);selectedRows.add(4);renderApproval()");
  assert.equal(run('picked().length'),1);
  assert.equal(run('approvalText()'),'');
  run("drafts.set(4,'<b>Новая запись</b>');renderApproval()");
  assert.match(table.innerHTML,/&lt;b&gt;Новая запись/);
  assert.equal(run("rowText(review.rows[3],'comment')"),'<b>Новая запись</b>');
  assert.equal(run('picked().length'),0);
  ids.get('review-search').value='DEMO-1';
  run("drafts.clear();renderApproval()");
  assert.doesNotMatch(table.innerHTML,/DEMO-2/);
  assert.equal(run("mode='api';render();plan().some(e=>e.ref==='DEMO-1')"),true);
  assert.equal(run("mode='all';runMode='ot';render();plan().reduce((a,r)=>a+r.h,0)"),2);
  ids.get('exp-est').checked = true;
  assert.equal(run('plan().reduce((a,r)=>a+r.h,0)'),3);
  assert.equal(ids.get('copy-plan').disabled,true);
});

test('Выгрузка портала делает только GET и не пишет поля профиля в файл', async () => {
  const tasks = [{id:3, title:'Заголовок',project:{identifier:'DEMO'},internal_id:1,description:'private'}];
  const endpoints = [];
  let blob;
  class MockURL extends URL {
    static createObjectURL(b) {blob=b;return 'blob:demo';}
  }
  const answers = ['2026-11-30','2026-12-06'];
  const scope = {
    window:{__NUXT__:{config:{public:{apiBase:'/api'}}}},
    location:{origin:'https://example.invalid'}, Blob, URL:MockURL, URLSearchParams, crypto:crypto.webcrypto, TextEncoder, AbortController, clearTimeout,
    localStorage:{getItem:()=>JSON.stringify({token:'synthetic'})},
    prompt:()=>answers.shift(), confirm:()=>true, setTimeout:()=>{},
    document:{createElement:()=>({click(){}})}, console:{log(){}, error:assert.fail},
    fetch:async (url,options)=>{
      assert.equal(options.method,'GET');
      assert.equal(options.redirect,'error');
      assert.equal(url.origin,'https://example.invalid');
      endpoints.push(url.pathname);
      let data = tasks;
      if (url.pathname.endsWith('/user')) data = {user:{id:'private', login:'private'}};
      if (url.pathname.includes('/timesheets/')) {
        assert.match(url.searchParams.get('date_until'),/^2026-12-06T23:59:59/);
        data = {employee:{id:'private'},time_spent:[{task:{id:3,title:'private'},entries:[
          {date:'2026-12-01',attributes:{time:{type:'pause',seconds_spent:100}}},
          {date:'2026-12-02',attributes:{time:{type:'work',overtime:false,seconds_spent:80,comment:'private'}}},
          {date:'2026-12-03',attributes:{event:{event_type:'private'}}}
        ]}]};
      }
      return {ok:true,json:async()=>({data})};
    }
  };
  await vm.runInNewContext(source('tracker/export-tracker-tasks.js'),scope);
  const payload = await blob.text();
  assert.doesNotMatch(payload,/private|synthetic|pause/);
  const result = JSON.parse(payload);
  assert.equal(result.tasks.length,1);
  assert.equal(result.tasks[0].roles.length,4);
  assert.equal(result.time_spent.length,2);
  assert.deepEqual(result.time_spent[0].attributes.task,{id:3});
  assert.equal(result.time_spent[0].attributes.time.overtime,false);
  assert.equal(endpoints.length,10);
});

async function mockImport({busy=false, rejected=false, failed=false, other=false, cancel=false, changed=false, stale=false}={}) {
  const nonce='test', base='https://example.invalid/api';
  const proof=crypto.createHash('sha256').update(JSON.stringify([nonce,base,'sample'])).digest('hex');
  const row={number:4,task_id:9,ref:'WEB-2',date:'2020-01-15',overtime:true,comment:'Исправлен поиск.',seconds_spent:1800};
  const plan={rows:[row],checked:true,binding:{nonce,proof}};
  const file=source('tracker/import-snippet.js').replace('/* APPROVED_PLAN */ null',()=>JSON.stringify(plan));
  const errors=[],posts=[],logs=[];
  const window={__NUXT__:{config:{public:{apiBase:'/api'}}}};
  let confirmations=0, checks=0;
  const scope={window,crypto:crypto.webcrypto,location:{origin:'https://example.invalid'},
    URL,URLSearchParams,TextEncoder,AbortController,setTimeout,clearTimeout,
    localStorage:{getItem:()=>JSON.stringify({token:'synthetic'})},
    console:{error:(...args)=>errors.push(args),log:(...args)=>logs.push(args),table:()=>{}},
    confirm:()=>++confirmations===1 || !cancel,
    fetch:async(url,options)=>{
      assert.ok(url.startsWith(base+'/'));
      assert.equal(options.redirect,'error');
      const {pathname}=new URL(url);
      let data;
      if (options.method==='POST') {
        assert.equal(pathname,'/api/service/project/time-entries');
        posts.push(JSON.parse(options.body));
        if (failed) throw Error('connection lost');
        data={id:42};
      } else {
        assert.equal(options.method,'GET');
        if (pathname.endsWith('/user')) data={user:{id:other?'other':'sample'}};
        else if (pathname.includes('/timesheets/')) {
          checks++;
          if (rejected) throw Error('not available');
          data={time_spent:busy || (changed && checks===2)
            ? [{entries:[{date:row.date,attributes:{event:{from:row.date,until:null}}}]}] : []};
        } else if (pathname.endsWith('/tasks/9')) data={id:9, project:{identifier:'WEB'},internal_id:2};
        else if (pathname.endsWith('/time-entries')) data=stale?[]:posts.map(p=>({...p,id:42}));
        else assert.fail('unexpected endpoint');
      }
      return {ok:true,json:async()=>({data})};
    }
  };
  await vm.runInNewContext(file,scope);
  assert.equal(posts.length,0);
  return {window,posts,errors,logs,row};
}
test('Импорт только подтверждённых строк с проверкой результата',async()=>{
  const {window,posts,errors,logs,row}=await mockImport();
  assert.equal(errors.length,0);
  const send=window.importTime;
  await send();
  assert.deepEqual(posts,[{task_id:9,user_id:'sample',type:'work',date:row.date,
    seconds_spent:1800,overtime:true,comment:row.comment}]);
  assert.ok(logs.some(v=>v[0].includes('Подтверждена строка')));
  await assert.rejects(send);
  assert.equal(posts.length,1);
});
test('Занятый день, смена пользователя, отмена и сбой сверки не приводят к записи',async()=>{
  for (const opts of [{busy:true},{rejected:true},{other:true},{cancel:true},{changed:true}]) {
    const {window,posts}=await mockImport(opts);
    if (opts.changed) await assert.rejects(window.importTime);
    else if (opts.cancel) await window.importTime();
    else assert.equal(window.importTime,undefined);
    assert.equal(posts.length,0);
  }
});
test('Не повторяет POST после потери ответа или отсутствия записи при сверке',async()=>{
  for (const opts of [{failed:true},{stale:true}]) {
    const {window,posts}=await mockImport(opts);
    const send=window.importTime;
    await assert.rejects(send);
    await assert.rejects(send);
    assert.equal(posts.length,1);
  }
});
