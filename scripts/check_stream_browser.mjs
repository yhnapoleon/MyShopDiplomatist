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
  ['late_delivery','您好，付款前可以先咨询吗？'],
];
const browser = await chromium.launch({channel:'msedge'});
const records=[];
try {
  const ctx=await browser.newContext({viewport:{width:1440,height:900}});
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
    await page.goto(origin+'/?view=buyer&shop=electronics&c='+cid);
    await page.getByRole('textbox',{name:'消息',exact:true}).fill(prompt);
    await page.evaluate(()=>{
      const visible=element=>{
        if(!element || !element.checkVisibility({visibilityProperty:true,opacityProperty:true}))return false;
        const r=element.getBoundingClientRect(), clip=element.closest('.log')?.getBoundingClientRect();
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
    await page.getByRole('button',{name:'发送',exact:true}).click();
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
    if(mode==='controlled' || onlyScenario){
      assert.equal(reply.completed_request_key,requestKey);
      assert.equal(trace.progress_end_ms,final,'Progress and the result should switch on the same sampled frame.');
      if(scenario==='retry' || scenario==='exhausted'){
        assert(trace.progress.some(p=>p.text.includes('恢复') || p.text.includes('中断')), 'Recovery was never shown.');
      }
    }
    records.push({scenario,cid,request_key:requestKey,status:terminal.status,reply_seq:reply.seq,reply:reply.text,
      first_progress_ms:first,first_to_final_ms:final-first,final_ms:final,progress_end_ms:trace.progress_end_ms,
      partial_visible:trace.partial_visible,progress:trace.progress});
    console.error(scenario,first,final,trace.progress.map(p=>p.text).join(' → '));
  }
  console.log(JSON.stringify(records));
} finally {await browser.close();}
