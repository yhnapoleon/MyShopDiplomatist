import React,{useState} from 'react';
import {BookOpen,Check,ChevronDown,CornerDownRight,FileCheck2,GitBranch,Layers,ReceiptText} from 'lucide-react';
import {CheckNodes} from './verification';
import './decision-path.css';

const units={item:'订单商品',parcel:'包裹',operation:'交易操作',order:'订单',product:'候选商品',ticket:'人工工单'};
export function DecisionPath({trace:t,source}){
  const [focus,setFocus]=useState(null);
  const selected=new Set(t.selected);
  const current=t.objects.find(o=>o.key===focus);
  const rules=current?t.rules.filter(r=>r.affected_objects?.includes(focus)):t.rules;
  return <section className="judgment-path" aria-label="办理判断路径">
    <div className="judgment-head"><span><GitBranch size={15}/>适用范围</span><small data-human={t.phase?.includes('人工')||t.phase?.includes('专员')||t.phase==='排队中'}>{t.phase}</small></div>
    <div className="judgment-root"><Layers size={16}/><strong>{t.context}</strong></div>
    <ul className="judgment-objects">{t.objects.map(o=><li key={o.key} data-active={selected.has(o.key)}>
      <CornerDownRight aria-hidden="true" size={14}/><button type="button" aria-pressed={focus===o.key} onClick={()=>setFocus(focus===o.key?null:o.key)}>
      <span><small>{units[o.unit]||o.unit}</small> {o.label}</span>
      <em>{selected.has(o.key)?'本次涉及':selected.size?'本次未涉及':'待选择'}</em></button></li>)}</ul>
    {!t.objects.length&&<p className="judgment-pending">等待可核对的业务对象</p>}
    <CheckNodes rules={rules} source={source}/>
    <details className="judgment-rules" open={focus?true:undefined}><summary><BookOpen size={14}/> 查看判断标准与依据 <b>{rules.length}</b><ChevronDown size={13}/></summary>
      {current&&<button className="judgment-reset" type="button" onClick={()=>setFocus(null)}>查看全部依据</button>}
      {rules.map((r,i)=><details className="judgment-rule" key={r.clause+':'+i}>
        <summary><span className="rule-dot"/><strong>{r.title}</strong><code>{r.clause}</code><ChevronDown size={13}/></summary>
        <p>{r.applies_when}</p><dl><dt>本次事实</dt><dd>{r.fact}</dd><dt>判断结果</dt><dd>{r.outcome}</dd>
          <dt>作用对象</dt><dd>{(r.affected_objects||[]).map(id=>t.objects.find(o=>o.key===id)?.label).filter(Boolean).join('、')||'待确定'}</dd></dl>
        {r.reference&&<blockquote><span><FileCheck2 size={13}/> 条款原文 · {source?.title} {r.revision?.slice(0,8)}</span>{r.reference}</blockquote>}
        {r.errors?.length>0&&<p className="judgment-pending">本条记录的引用或对象仍待核对。</p>}
      </details>)}
      {!rules.length&&<p className="judgment-pending">本次没有对这项对象作出规则判断。</p>}
      {source&&<details className="policy-original"><summary>{source.title} · 查看完整版本</summary><pre>{source.text}</pre></details>}
    </details>
    <div className="judgment-result"><Check aria-hidden="true" size={15}/><span>{t.conclusion}</span></div>
    {t.receipts?.length>0&&<div className="judgment-receipts">{t.receipts.map((r,i)=><span key={i}><ReceiptText size={12}/>{r.label} <code>{r.value}</code></span>)}</div>}
  </section>;
}
