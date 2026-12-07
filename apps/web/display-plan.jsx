import React,{useState} from 'react';
import './display-plan.css';

const money=n=>'¥'+(n/100).toFixed(2);

export function WiringReceipt({quote:q}){
  return <section className="wiring-receipt" aria-label={q.connection?"方案明细":"同单商品明细"}>
    <p className="wiring-path">{q.connection}</p>
    <ul>{q.routes?.map(r=><li key={r}>{r}</li>)}</ul>
    {q.comparisons?.length>0&&<details className="wire-comparison"><summary>查看同类线材比价与库存</summary><table><thead><tr>{['线路 / 商品','长度','店价','库存','选择依据'].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{q.comparisons.map(x=><tr key={x.leg+x.sku}><td>{x.leg} · {x.title}</td><td>{x.meters} m</td><td>{money(x.cents)}</td><td>{x.available}</td><td>{x.reason}</td></tr>)}</tbody></table></details>}
    {q.items.map(x=><div className="wiring-product" key={x.sku}><img src={x.image} alt=""/><span>{x.title}<small>{x.option} · {money(x.cents)} × {x.qty}{x.unit_paid && " · 分摊优惠 "+money(x.allocated_discount)+" · 实付 "+money(x.unit_paid.reduce((a,b)=>a+b,0))}</small></span><b>{money(x.cents*x.qty)}</b></div>)}
    <div className="wiring-total"><span>商品合计</span><b>{money(q.subtotal)}</b></div>
    <div className="wiring-total deal"><span>{q.promotion}</span><b>−{money(q.discount)}</b></div>
    <div className="wiring-total"><strong>实付</strong><strong>{money(q.paid)}</strong></div>
  </section>;
}

export function DisplayPlan({row,cid,api,busy}){
  const card=row.display_plan;
  const [values,set]=useState(card.answers),[pending,lock]=useState(false),[error,report]=useState(''),[finished,finish]=useState(false);
  const fields=card.fields;
  const ready=fields.every(f=>values[f.key]!==undefined&&values[f.key]!=='');
  const disabled=busy||pending||finished;
  async function act(pay,choice){
    lock(true);report('');
    try{
      const body={revision:card.revision};
      if(choice)body.answers={offer_choice:choice};else if(!pay)body.answers=Object.fromEntries(fields.map(f=>[f.key,Object.keys(f.choices).length?values[f.key]:Number(values[f.key])]));
      if(!pay&&!choice)for(const f of fields){if(f.ranges && values["band_"+f.key.at(-1)])body.answers["band_"+f.key.at(-1)]=values["band_"+f.key.at(-1)]}
      await api('/v1/store/display-plans/'+cid+(pay?'/checkout':'/answers'),body);
      finish(true);
      if(pay)location.assign('/?view=order&shop=electronics&c='+cid);
    }catch(e){report(e.message)}finally{lock(false)}
  }
  return <section className="display-plan" aria-label={card.title}>
    <small>双屏布线咨询{card.stage<6?' · '+card.title:''}</small>
    <h3>{card.quote?card.title:card.question}</h3>
    {card.quote?<WiringReceipt quote={card.quote}/>:fields.map(f=><fieldset key={f.key} disabled={disabled}><legend>{f.label}</legend>
      {Object.keys(f.choices).length?<div className="wiring-choices">{Object.entries(f.choices).map(([v,label])=><button type="button" aria-pressed={values[f.key]===v} key={v} onClick={()=>set({...values,[f.key]:v})}>{label}</button>)}</div>
      :<>{f.ranges&&<div className="wiring-choices">{Object.entries(f.ranges).map(([label,upper])=><button type="button" key={label} aria-pressed={values['band_'+f.key.at(-1)]===label} onClick={()=>set({...values,[f.key]:upper,['band_'+f.key.at(-1)]:label})}>{label}</button>)}</div>}{f.ranges&&<small>也可自行估计（米） </small>}<input type="number" aria-label={f.label} step="any" min={f.key.startsWith('wire')?0:0.01} max={f.key==='usb_volts'?60:f.key==='usb_amps'?10:100} value={values[f.key]??''} onChange={e=>set({...values,[f.key]:e.target.value,...(f.ranges?{['band_'+f.key.at(-1)]:null}:{})})}/></>}</fieldset>)}
    {card.quote?.upgrade&&<section className="offer-comparison"><b>同样是 3 米，换一款再算满减</b><p>基础清单 {money(card.quote.upgrade.base_paid)}。换成 {card.quote.upgrade.alternative.find(x=>x.sku!==card.quote.items[0]?.sku)?.title}，小计 {money(card.quote.upgrade.subtotal)}，活动后 {money(card.quote.upgrade.paid)}，实际{card.quote.upgrade.delta<=0?'少付':'多付'} {money(Math.abs(card.quote.upgrade.delta))}。</p><button disabled={disabled} onClick={()=>act(false,card.quote.upgrade.accepted?'basic':'upgrade')}>{card.quote.upgrade.accepted?'换回基础清单':'采用优惠方案'}</button></section>}
    {card.quote?.offer&&<details><summary>购买与部分退货优惠规则</summary><p>{card.quote.offer.terms}</p>{card.quote.return_terms&&<p>{card.quote.return_terms}</p>}</details>}
    {card.known.length>0&&<details><summary>已确认的现场条件</summary>{card.known.map(x=><div key={x}>{x}</div>)}</details>}
    {card.quote?(card.quote.items.length?<button className="wiring-submit" disabled={disabled||!card.quote.available} onClick={()=>act(true)}>{card.quote.available?'确认支付 '+money(card.quote.paid):'所选商品库存不足'}</button>:<p>现有设备已够用，无需加购。</p>):
      <button className="wiring-submit" disabled={disabled||!ready} onClick={()=>act(false)}>{finished?'已提交':'按这些条件继续'}</button>}
    {error&&<p role="alert">{error}</p>}
  </section>
}

