import React,{useRef,useState} from 'react';
import {BookOpen,Calculator,ChevronRight,FileSearch,GitBranch,ReceiptText,Scale,X} from 'lucide-react';

const money=(cents,currency='CNY')=>new Intl.NumberFormat('zh-CN',{style:'currency',currency}).format(cents/100);

export function CheckNodes({rules=[],source}){
  const dialog=useRef(null),[selected,setSelected]=useState(null);
  if(!rules.length)return null;
  return <div className="check-nodes"><div className="figure-caption"><GitBranch size={15}/>办理核对节点</div>
    <ol aria-label="逐项查看办理依据">{rules.map((r,i)=><li key={i}><button type="button" aria-haspopup="dialog" onClick={()=>{setSelected(r);dialog.current.showModal();}}>
      <span className="node-marker">{i+1}</span><span>{r.title}</span><ChevronRight size={13}/></button></li>)}</ol>
    <dialog className="check-dialog" ref={dialog} aria-label="核对明细"><header><span><FileSearch size={18}/>{selected?.title}</span><button aria-label="关闭核对明细" onClick={()=>dialog.current.close()}><X size={18}/></button></header>
      {selected&&<><dl>{[['规则编号',selected.clause],['适用条件',selected.applies_when||selected.rule],['本次事实',selected.fact],['核对结果',selected.outcome]].filter(([,v])=>v).map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{v}</dd></React.Fragment>)}</dl>
        {selected.reference&&<blockquote><BookOpen size={15}/> {source?.title||'条款原文'}<p>{selected.reference}</p></blockquote>}</>}
    </dialog></div>;
}

export function MoneyChecks({row}){
  const p=row.refund_preview, offer=row.offer?.details;
  const quotes=row.refund_quotes||[];
  const units=p?.unit_amounts_cents||[];
  return <>
    {quotes.filter(q=>Array.isArray(q?.quantity_quotes)).map(q=><figure className="money-sheet" key={q.order_ref+':'+q.line}><figcaption><Scale size={16}/>不同件数可退多少</figcaption>
      <small>{q.order_ref} · {q.label} · 可退 {q.available_quantity} 件</small>
      {q.quantity_quotes.map(v=><div className="quote-line" key={v.quantity}><span>{v.quantity} 件</span><i><b style={{width:(100*v.amount_cents/Math.max(1,...q.quantity_quotes.map(x=>x.amount_cents)))+'%'}}/></i><strong>{money(v.amount_cents,q.currency)}</strong></div>)}
      {q.payment_summary&&<small>原支付方式 · {q.payment_summary}</small>}</figure>)}
    {p&&units.length>0&&<figure className="money-sheet"><figcaption><Calculator size={17}/>逐件实付核对</figcaption>
      <div className="sum-terms">{units.map((v,i)=><React.Fragment key={i}>{i>0&&<em>＋</em>}<span>第 {p.unit_numbers?.[i]??i+1} 件<b>{money(v,p.currency)}</b></span></React.Fragment>)}</div>
      <div className="sum-total"><span>预计退款</span><strong>{money(p.amount_cents,p.currency)}</strong></div>
      {p.payment_summary&&<small>原路退至 {p.payment_summary}</small>}</figure>}
    {Number.isInteger(offer?.price_difference_cents)&&<figure className="money-sheet"><figcaption><ReceiptText size={16}/>规格变更试算</figcaption>
      <div className="change-offer"><span>{offer.original}</span><ChevronRight size={16}/><span>{offer.offer}</span></div>
      {Number.isInteger(offer.unit_paid_cents)&&<small>原件实付 {money(offer.unit_paid_cents)} · 目标规格 {money(offer.target_cents)}</small>}
      <div className="sum-total"><span>{offer.price_difference_cents<0?'差价（目标更低）':offer.price_difference_cents>0?'需补差价':'无需补差价'}</span><strong>{money(Math.abs(offer.price_difference_cents))}</strong></div></figure>}
  </>;
}

export function GuideTrail({ui,evidence}){
  if(!ui.trail?.length)return null;
  const trail=[...ui.trail];
  if(['result','followup'].includes(ui.step))trail.push({label:'资料',value:evidence.length?evidence[0].title:'暂无匹配记录'});
  return <ol className="guide-trail" aria-label="本次排查路径">{trail.map(s=><li key={s.label}><small>{s.label}</small><b>{s.value}</b></li>)}</ol>;
}


export function WorkSteps({steps,live=false,note}){
  if(!live && !steps?.length)return null;
  return <section className="work-steps" aria-label={live?'正在办理':'本轮办理过程'}>
    <strong><GitBranch size={14}/>{live?'客服正在办理':'本轮办理过程'}</strong>
    {live && <small>{note || '正在接收您的问题…'}</small>}
    <ol>{(live?[...(steps||[])].reverse():steps)?.map((s,i)=><li key={i} data-state={s.state} data-failed={s.failed}>
      <span>{s.tool&&<b>{s.state==='running'?'执行中':s.failed?'未完成':'已返回'} · </b>}{s.label}</span>
      {s.subject&&<small>{s.subject}</small>}
      {s.state!=='running'&&<small>{s.note}</small>}{s.tool&&<code>{s.tool}</code>}
    </li>)}</ol>
  </section>;
}
