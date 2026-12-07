import React,{useEffect,useRef,useState} from 'react';
import {CaseFiles} from './case-files';
import {canRetryRead,readWithRetry} from './buyer-read';

export function ReturnInspection({row,cid,api,current=true}){
 const data=row.return_inspection, base='/v1/store/inspections/'+cid+'/'+row.case_id;
 const [line,choose]=useState(data.selected||''),[intent,usage]=useState(data.intent||'unspecified'),[condition,conditionTo]=useState(data.condition||'unknown'),[note,write]=useState('');
 const [checks,update]=useState([]),[busy,lock]=useState(false),[done,finish]=useState(''),[error,report]=useState('');
 const form={line,intent,condition,note};
 const checkpoint=useRef(null),[resume,restart]=useState(0),[canRetry,allowRetry]=useState(false);
 useEffect(()=>{
   const key=JSON.stringify([base,line,intent,condition]);
   if(checkpoint.current?.key!==key){checkpoint.current={key,next:0};update([]);}
   report('');allowRetry(false);
   if(!line)return;
   const controller=new AbortController();
   async function run(){
     for(let i=checkpoint.current.next;i<data.steps.length;i++){
       const step=data.steps[i];
       const subject=({purchase:"订单商品",consultation:"购前对话",policy:"签收与退货条款",settlement:"退款明细"})[step];
       try{
         const result=await readWithRetry(signal=>api(base+'/checks/'+step,form,{},signal),controller.signal,
           ()=>report(subject+'暂时没有返回，正在重查。'));
         if(controller.signal.aborted)return;
         report('');checkpoint.current.next=i+1;
         update(prev=>[...prev,{...result,received:new Date().toLocaleTimeString('zh-CN',{hour12:false})}]);
       }catch(e){
         if(controller.signal.aborted)return;
         allowRetry(canRetryRead(e));
         report(canRetryRead(e)?subject+'暂时没有取得回执，稍后可从这里继续核查。':e.message);
         return;
       }
     }
   }
   run();return()=>controller.abort();
 },[line,intent,condition,base,resume]);
 async function act(action){lock(true);report('');
   try{const r=await api(base+'/decision',{...form,action});finish(r.ticket_ref?'资料已交接 · '+r.ticket_ref:'退款预览已生成，请在下方核对。');report('');allowRetry(false)}
   catch(e){report(!e.status||e.status>=500?'暂时没收到办理回执，请先查看本事项的最新进度，再决定是否继续。':e.message)}finally{lock(false)}
 }
 const complete=checks.length===data.steps.length;
 const policyPaused=canRetry&&data.steps[checks.length]==='policy';
 return <section className="display-plan return-inspection"><small>退货与争议核查 · {data.order}</small><h3>{data.selected?"这次要处理的商品":"想退哪一件？"}</h3>
 <select aria-label="选择退货商品" value={line} onChange={e=>choose(e.target.value)} disabled={!!done}><option value="">选择商品</option>{data.lines.map(x=><option value={x.line} key={x.line}>{x.label}</option>)}</select>
 {line&&<>{(!data.display_lines || data.display_lines.includes(line))&&<fieldset><legend>现在想怎么用？</legend><select aria-label="现在的用途" value={intent} onChange={e=>usage(e.target.value)}><option value="unspecified">与用途无关 / 还没说</option><option value="different">两块屏要显示不同内容</option><option value="same">两块屏放相同画面</option><option value="changed">我的用途后来变了</option></select></fieldset>}
 <fieldset><legend>收到的实物怎么样？</legend><select aria-label="实物情况" value={condition} onChange={e=>conditionTo(e.target.value)}><option value="unknown">还没确认</option><option value="complete">只拆开看过，商品完好，包装配件及随附资料齐全</option><option value="damage">收到时发现外观损伤</option><option value="missing">包装或配件有缺失</option></select></fieldset>
 <ol className="inspection-path" aria-label="实时核查记录" aria-live="polite">{checks.map(c=><li key={c.step}><b>{c.title}</b> <small>已核对 · {c.received}</small><p>{c.conclusion}</p><details><summary>查看核查依据</summary>{c.details.map((s,i)=><p key={i}>{s}</p>)}{c.source&&<a href={c.source} target="_blank" rel="noreferrer">市场监管总局 · 七日无理由退货办法</a>}</details></li>)}{!complete&&!error&&<li>正在查询{({purchase:"订单行",consultation:"购前对话",policy:"签收与条款",settlement:"成交分摊"})[data.steps[checks.length]]}…</li>}</ol>
 {['damage','missing'].includes(condition)&&<div><p>请拍一张能看清接口或缺件位置的近照。若有外箱受压痕迹，可补一张外箱照。图片会交给处理人核实。</p><CaseFiles api={api} line={line} item={{id:row.case_id,kind:'refund',phase:'open'}}/></div>}
 <label>想补充的情况<input aria-label="补充现场情况" value={note} onChange={e=>write(e.target.value)} maxLength={500}/></label>
 {current&&!policyPaused&&<div className="wiring-choices">{checks.find(c=>c.step==='policy')?.eligible&&checks.at(-1)?.quantity>0&&<button disabled={!complete||busy||!!done} onClick={()=>act('preview')}>核对这件商品的退款申请</button>}<button disabled={!complete||busy||!!done} onClick={()=>act('handoff')}>把这些材料交给专席</button></div>}
 {done&&<p role="status">{done}</p>}</>}{error&&<p role="status">{error} {canRetry&&<button type="button" disabled={busy||!!done} onClick={()=>restart(n=>n+1)}>继续核查</button>}
 {policyPaused&&current&&<button type="button" disabled={busy||!!done} onClick={()=>act('handoff_policy')}>请店员接着核对条款</button>}</p>}</section>
}

