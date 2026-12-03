import React,{useEffect,useState} from 'react';
import {CaseFiles} from './case-files';

export function ReturnInspection({row,cid,api,current=true}){
 const data=row.return_inspection, base='/v1/store/inspections/'+cid+'/'+row.case_id;
 const [line,choose]=useState(data.selected||''),[intent,usage]=useState(data.intent||'unspecified'),[condition,conditionTo]=useState(data.condition||'unknown'),[note,write]=useState('');
 const [checks,update]=useState([]),[busy,lock]=useState(false),[done,finish]=useState(''),[error,report]=useState('');
 const form={line,intent,condition,note};
 useEffect(()=>{
   if(!line)return;
   let active=true;
   async function run(){update([]);report('');
     try{for(const step of data.steps){const r=await api(base+'/checks/'+step,form);if(!active)return;update(prev=>[...prev,{...r,received:new Date().toLocaleTimeString("zh-CN",{hour12:false})}])}}
     catch(e){if(active)report(e.message)}
   }run();return()=>{active=false};
 },[line,intent,condition,base]);
 async function act(action){lock(true);report('');
   try{const r=await api(base+'/decision',{...form,action});finish(r.ticket_ref?'资料已交接 · '+r.ticket_ref:'退款预览已生成，请在下方核对。')}
   catch(e){report(e.message)}finally{lock(false)}
 }
 const complete=checks.length===data.steps.length;
 return <section className="display-plan return-inspection"><small>退货与争议核查 · {data.order}</small><h3>{data.selected?"这次要处理的商品":"想退哪一件？"}</h3>
 <select aria-label="选择退货商品" value={line} onChange={e=>choose(e.target.value)} disabled={!!done}><option value="">选择商品</option>{data.lines.map(x=><option value={x.line} key={x.line}>{x.label}</option>)}</select>
 {line&&<><fieldset><legend>现在想怎么用？</legend><select aria-label="现在的用途" value={intent} onChange={e=>usage(e.target.value)}><option value="unspecified">与用途无关 / 还没说</option><option value="different">两块屏要显示不同内容</option><option value="same">两块屏放相同画面</option><option value="changed">我的用途后来变了</option></select></fieldset>
 <fieldset><legend>收到的实物怎么样？</legend><select aria-label="实物情况" value={condition} onChange={e=>conditionTo(e.target.value)}><option value="unknown">还没确认</option><option value="complete">只拆开看过，商品完好，包装配件及随附资料齐全</option><option value="damage">收到时发现外观损伤</option><option value="missing">包装或配件有缺失</option></select></fieldset>
 <ol className="inspection-path" aria-label="实时核查记录" aria-live="polite">{checks.map(c=><li key={c.step}><b>{c.title}</b> <small>已核对 · {c.received}</small><p>{c.conclusion}</p><details><summary>查看核查依据</summary>{c.details.map((s,i)=><p key={i}>{s}</p>)}{c.source&&<a href={c.source} target="_blank" rel="noreferrer">市场监管总局 · 七日无理由退货办法</a>}</details></li>)}{!complete&&!error&&<li>正在查询{({purchase:"订单行",consultation:"购前对话",policy:"签收与条款",settlement:"成交分摊"})[data.steps[checks.length]]}…</li>}</ol>
 {['damage','missing'].includes(condition)&&<div><p>请拍一张能看清接口或缺件位置的近照。若有外箱受压痕迹，可补一张外箱照。图片会交给处理人核实。</p><CaseFiles api={api} line={line} item={{id:row.case_id,kind:'refund',phase:'open'}}/></div>}
 <label>想补充的情况<input aria-label="补充现场情况" value={note} onChange={e=>write(e.target.value)} maxLength={500}/></label>
 {current&&<div className="wiring-choices">{checks.find(c=>c.step==='policy')?.eligible&&checks.at(-1)?.quantity>0&&<button disabled={!complete||busy||!!done} onClick={()=>act('preview')}>核对这件商品的退款申请</button>}<button disabled={!complete||busy||!!done} onClick={()=>act('handoff')}>把这些材料交给专席</button></div>}
 {done&&<p role="status">{done}</p>}</>}{error&&<p role="alert">{error}</p>}</section>
}

