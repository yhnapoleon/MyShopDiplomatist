import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium} from 'playwright-core';

const [origin, mode, onlyScenario] = process.argv.slice(2);
const cases = mode === 'live' ? [
  ['presale','柜台想接两块屏幕，应该怎么买？'],
  ['shipment','查一下 E-1001 的充电宝，包裹现在到哪儿了？'],
  ['refund','E-1001 的充电宝不想要了，能先算一下能退多少钱吗？'],
  ['complaint','我的充电宝订单 E-1001 一直没人处理，想投诉，请帮我转给店员。'],
] : [
  ['slow','你好，下单前方便咨询吗？'],
  ['retry','你好，买东西之前可以问问题吗？'],
  ['exhausted','请问现在可以咨询吗？'],
  ['tool_lookup','帮我看下包裹扫描。'],
  ['tool_error','帮我查另一行包裹。'],
  ['tool_fallback','网页断线后再查包裹。'],
  ['late_delivery','您好，付款前可以先咨询吗？'],
];
const browser = await chromium.launch({channel:'msedge'});
const records=[];
try {
  const size={width:1440,height:900};
  const recordVideo=process.env.STREAM_VIDEO_DIR?{dir:process.env.STREAM_VIDEO_DIR,size}:undefined;
  const ctx=await browser.newContext({viewport:size,recordVideo});
  const page=await ctx.newPage();
  const api=ctx.request;
  async function post(path,data){
    const res=await api.post(origin+path,{data});
    assert(res.ok(),await res.text());
    return res.json();
  }
  await post('/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});
  await post('/v1/account/buyer/shop',{merchant:'electronics'});
  for(const [scenario,prompt] of cases){
    if(onlyScenario && scenario!==onlyScenario)continue;
    if(scenario==='late_delivery'){
      await page.addInitScript(()=>{
        const Native=window.EventSource;
        window.EventSource=class extends Native{
          set onmessage(handler){
            super.onmessage=event=>setTimeout(()=>{
              handler.call(this,event);
              window.forwardedSeq=JSON.parse(event.data).seq;
            },4500);
          }
        };
      });
    }
    const {conversation_id:cid}=await post('/v1/conversations',{client_event_id:randomUUID()});
    const path='/v1/conversations/'+cid;
    if(scenario==='tool_fallback')await page.route('**/progress/*/events',r=>r.abort());
    await page.goto(origin+'/?view=buyer&shop=electronics&c='+cid);
    await page.getByRole('textbox',{name:'消息',exact:true}).fill(prompt);
    await page.evaluate(()=>{
      const visible=element=>{
        if(!element || !element.checkVisibility({visibilityProperty:true,opacityProperty:true}))return false;
        const r=element.getBoundingClientRect(), clip=element.closest('.log,footer .work-steps')?.getBoundingClientRect();
        return Math.min(r.bottom,innerHeight,clip?.bottom??innerHeight)>Math.max(r.top,0,clip?.top??0) &&
          Math.min(r.right,innerWidth,clip?.right??innerWidth)>Math.max(r.left,0,clip?.left??0);
      };
      document.querySelector('.message-composer').addEventListener('submit',()=>{
        const start=performance.now();
        const trace={progress:[],messages:{},partial_visible:false,progress_end_ms:null};
        window.streamProbe=trace;
        let last='';
        function sample(){
          const ms=Math.round(performance.now()-start);
          const node=document.querySelector('footer [role="status"] .work-steps');
          const note=node?.querySelector(':scope > small');
          const text=visible(note)?note.innerText:'';
          const steps=node?[...node.querySelectorAll('li')].filter(visible).map(li=>li.innerText):[];
          const key=JSON.stringify([text,steps]);
          if(text && key!==last)trace.progress.push({ms,text,steps});
          if(!text && trace.progress.length && trace.progress_end_ms===null)trace.progress_end_ms=ms;
          last=key;
          for(const msg of document.querySelectorAll('.message.agent,.message.notice')){
            const bubble=msg.querySelector('.bubble');
            if(visible(bubble) && bubble.innerText.trim()){
              trace.messages[msg.dataset.eventSeq]??=ms;
            }
          }
          if(document.body.innerText.includes('未完成草稿标记'))trace.partial_visible=true;
          if(!trace.stop)requestAnimationFrame(sample);
        }
        requestAnimationFrame(sample);
      },{capture:true,once:true});
    });
    const admitted=page.waitForResponse(r=>r.url()===origin+path+'/messages' && r.request().method()==='POST');
    const capture=async()=>{
      if(scenario==='tool_lookup' && process.env.STREAM_TOOL_SCREENSHOT){
        await page.locator('footer li[data-state="running"]').filter({hasText:'E-1001'}).waitFor();
        await page.locator('footer .work-steps').screenshot({path:process.env.STREAM_TOOL_SCREENSHOT});
      }
    };
    await Promise.all([capture(),page.getByRole('button',{name:'发送',exact:true}).click()]);
    const response=await admitted;
    assert.equal(response.status(),202);
    const requestKey=response.request().postDataJSON().client_event_id;
    const progUrl=origin+path+'/progress/'+requestKey;
    let terminal;
    for(const deadline=Date.now()+110000; Date.now()<deadline;){
      const res=await api.get(progUrl);
      assert(res.ok());
      terminal=await res.json();
      if(['completed','failed','superseded'].includes(terminal.status))break;
      await new Promise(resolve=>setTimeout(resolve,350));
    }
    assert.equal(terminal.status,scenario==='exhausted'?'failed':'completed');
    const history=await (await api.get(origin+path+'/messages')).json();
    const reply=history.events.findLast(e=>e.role===(scenario==='exhausted'?'notice':'agent'));
    assert(reply?.text,JSON.stringify(history));
    await page.waitForFunction(seq=>window.streamProbe?.messages[seq]!==undefined,reply.seq,{timeout:10000});
    await page.waitForFunction(()=>window.streamProbe?.progress_end_ms!==null,undefined,{timeout:6000});
    if(scenario==='late_delivery'){
      await page.waitForFunction(seq=>window.forwardedSeq>=seq,reply.seq,{timeout:10000});
      assert.equal(await page.locator('.message[data-event-seq="'+reply.seq+'"]').count(),1);
    }
    const trace=await page.evaluate(()=>{window.streamProbe.stop=true;return window.streamProbe;});
    const first=trace.progress[0].ms, final=trace.messages[reply.seq];
    assert(first<final && !trace.partial_visible);
    if(scenario==='exhausted')assert.match(reply.text,/消息已保留/);
    if(scenario.startsWith('tool_')){
      const lastState=scenario==='tool_error'?'未完成':'已返回';
      const active=trace.progress.find(p=>p.steps.some(s=>s.includes('执行中') && s.includes('get_shipment') && s.includes('E-1001')));
      const settled=trace.progress.find(p=>p.steps.some(s=>s.includes(lastState) && s.includes('get_shipment')));
      assert(active && settled && active.ms<settled.ms && settled.ms<final,JSON.stringify(trace.progress));
      const saved=reply.checks_performed.find(s=>s.tool==='get_shipment');
      assert(saved.subject.includes('E-1001') && saved.failed===(scenario==='tool_error'));
      if(!saved.failed)assert(saved.note.includes('E-101'),JSON.stringify(saved));
      await page.reload();
      await page.locator('.message[data-event-seq="'+reply.seq+'"] .work-steps code').filter({hasText:'get_shipment'}).first().waitFor();
      if(scenario==='tool_lookup'){
        const other=await browser.newContext();
        try {
          const login=await other.request.post(origin+'/v1/demo/session',{data:{merchant:'electronics',buyer:'buyer-b'}});
          assert(login.ok());
          for(const url of [progUrl,progUrl+'/events'])assert.equal((await other.request.get(url)).status(),404);
        } finally {await other.close();}
      }
      if(scenario==='tool_fallback')await page.unroute('**/progress/*/events');
    }
    if(mode==='controlled' || onlyScenario){
      assert.equal(reply.completed_request_key,requestKey);
      assert.equal(trace.progress_end_ms,final,'Progress and the result should switch on the same sampled frame.');
      if(scenario==='retry' || scenario==='exhausted'){
        assert(trace.progress.some(p=>p.text.includes('恢复') || p.text.includes('中断')), JSON.stringify(trace.progress));
      }
    }
    records.push({scenario,cid,request_key:requestKey,status:terminal.status,reply_seq:reply.seq,reply:reply.text,
      first_progress_ms:first,first_to_final_ms:final-first,final_ms:final,progress_end_ms:trace.progress_end_ms,
      partial_visible:trace.partial_visible,progress:trace.progress,checks_performed:reply.checks_performed??[]});
    console.error(scenario,first,final,trace.progress.map(p=>p.text).join(' → '));
  }
  await ctx.close();
  console.log(JSON.stringify(records));
} finally {await browser.close();}
