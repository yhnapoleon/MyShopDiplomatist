import React from 'react';
import {ArrowRight,Check,ChevronLeft,LoaderCircle,Sparkles} from 'lucide-react';
import {catalog,ProgressList,shopName} from './studio';

export function journeyStep(run,events,cases,sale){
  const replies=events.filter(e=>e.role==='agent'||e.role==='notice');
  const fit=replies.filter(e=>e.ui?.preset==='variant_compare'&&e.evidence?.some(s=>s.fields?.sleeve_cm));
  const ticket=cases.find(c=>c.ticket_ref);
  if(run.scenario==='fit'){
    if(!fit.length){
      if(replies.at(-1)?.ui?.preset==='variant_picker')return {index:0,hint:'流程需要先选款。请在对话卡片中点「联名款」。',fallback:'联名款'};
      return {index:0,hint:'向店员询问两款 M 码的袖长，结果可以点开查看原表。',action:'比较两款 M 码',text:'比较常规款 M 和联名款 M 的袖长'};
    }
    const model=replies.find(e=>e.flow_trace?.proposal)?.flow_trace.proposal;
    const changed=fit.find(e=>e.evidence.some(s=>s.sku==='collab' && s.size==='L'));
    if(changed)return {index:3,summary:'改码已完成',hint:changed.text,
      note:model?.accepted?'DeepSeek 已从原话提取「'+model.value+'」，保留常规款尺码。':'本次通过明确尺码完成查询。',model};
    if(model&&!model.accepted)return {index:1,hint:'这次模型没有给出可采用的改码结果。可以明确指定“联名款改 L”继续查表。',
      action:'明确改为 L',text:'联名款改 L',model};
    return {index:1,hint:'买家改了主意：“联名那件别拿 M 了，换成 L，常规的不动。” 点击后调用一次 DeepSeek。',
      action:'让 DeepSeek 理解改码',text:'联名那件别拿 M 了，换成 L，常规的不动。',case_id:fit[0].case_id};
  }
  if(run.scenario==='device'){
    const row=replies.at(-1);
    if(row?.evidence_status==='supported' && row.evidence?.some(e=>e.fields?.protocol))return {index:3,summary:'已核对兼容结果',hint:row.text};
    if(row?.ui?.preset==='device_picker')return {index:1,hint:'在对话卡片选择 iPhone 15。店员会接着核对线材。',fallback:'iPhone 15'};
    if(row?.ui?.preset==='cable_picker')return {index:1,hint:'在对话卡片选择 USB-C to USB-C，再查看协议和原表。',fallback:'USB-C to USB-C'};
    return {index:0,hint:'先不提供型号，观察店员怎样只问办理所需的信息。',action:'询问有线快充',text:'这款充电宝可以有线快充吗？'};
  }
  const shipment=cases.find(c=>c.kind==='shipment' && c.state.shipment);
  if(run.scenario==='complaint'){
    if(ticket?.phase==='resolved')return {index:4,summary:'这张工单已办结',hint:'公开处理结果已回到买家的原会话。',ticket};
    if(ticket)return {index:2,hint:'把这张工单交给坐席。核对签收包裹后，领取并向买家回复。',ticket,
      link:'/?view=desk&shop=apparel&case='+ticket.id+'&return_c='+run.conversation_id,action:'前往坐席接手'};
    if(shipment)return {index:1,hint:'蓝色包裹还在运输中。现在替买家报告另一件已签收的空包。',action:'报告签收空包',text:'算了，签收那件盒子里也没有货，转人工'};
    return {index:0,hint:'这笔订单分成蓝、白两个包裹，先查蓝色商品。',action:'查看蓝色包裹',text:'查订单 A-4001 的蓝色商品物流'};
  }
  const refund=cases.find(c=>c.kind==='refund');
  if(sale?.status==='accepted')return {index:4,summary:'退款申请已受理',hint:'订单 '+sale.order_ref+' 的 '+sale.quantity+' 件商品已提交退款申请，金额 ¥'+(sale.amount_cents/100).toFixed(2)+'。'+sale.next_step+'。',note:'售后单号 '+sale.upstream_ref};
  if(refund?.state.operation_id)return {index:3,hint:sale?.text || '申请已提交，点击查询模拟上游是否已经受理。',action:'查询售后回执',sale:true,operation:refund.state.operation_id};
  if(refund?.state.refund_preview)return {index:2,hint:'请核对聊天中的确认卡。一件商品预计 89 元，点「确认申请」才会提交。'};
  if(shipment)return {index:1,hint:'这次演示使用独立订单 '+run.order_ref+'。只退当前商品一件，先看店员试算。',action:'帮我试算一件',text:'订单 '+run.order_ref+' 蓝色商品退一件，原因是买错了'};
  return {index:0,hint:'已准备演示订单 '+run.order_ref+'，先查蓝色商品的包裹。',action:'查看这笔订单的物流',text:'查订单 '+run.order_ref+' 的蓝色商品物流'};
}

export function Guide({run,step,busy,send,query,layout}){
  const s=catalog[run.scenario],Icon=s.icon,done=step.index===s.steps.length;
  return <div className="guide"><a className="back-link" href="/?view=studio"><ChevronLeft size={16}/> 所有演示</a>
    <div className="guide-icon"><Icon size={23}/></div><small>{shopName[s.shop]} · {s.role}体验</small><h2>{s.name}</h2>
    <ProgressList steps={s.steps} index={step.index}/>
    <div className={'guide-action'+(done?' complete':'')} aria-live="polite"><strong>{done?<Check size={16}/>:<span className="step-dot"/>}
      {step.summary || '现在这样做'}</strong><p>{step.hint}</p>{step.note && <p>{step.note}</p>}
      {step.model?.request_id && <details><summary>查看模型回执</summary><small>{step.model.model} · {step.model.usage?.total_tokens} tokens</small><small>请求编号 {step.model.request_id}</small>
        <small>原话：{step.model.quote}</small></details>}
      {step.link?<a className="primary" href={step.link}>{step.action}<ArrowRight size={15}/></a>:step.action?
        <button className="primary" disabled={busy} onClick={()=>step.sale?query(step.operation):send({text:step.text,...(step.case_id?{case_id:step.case_id}:{})})}>
          {busy?<LoaderCircle size={16} className="spin"/>:step.action.includes('DeepSeek')?<Sparkles size={16}/>:null}{step.action}<ArrowRight size={15}/></button>:
          (step.fallback && layout==='text')?<button disabled={busy} onClick={()=>send({text:step.fallback})}>回复 {step.fallback}</button>:null}
      {done && <a className="guide-return" href="/?view=studio">选择下一段演示 <ArrowRight size={14}/></a>}
    </div></div>;
}
