import {DecisionCard} from './advisor';
import {canRetryRead,readWithRetry} from './buyer-read';
import React,{useEffect,useRef,useState} from 'react';
import {ChevronLeft,CreditCard,Minus,Package,Plus,Truck} from 'lucide-react';
import {currency as money, fulfillment as stateName, shopNames as shopName, refundStatus as refundLabel, OrderEvents, merchantTask, linkTo, visitStatus as status} from './portal';

const shops=Object.keys(shopName);

function FulfillmentQuantity({visit}) {
  const awaitingShipment = visit.fulfillment === 'unshipped';
  const canceled = awaitingShipment
    ? visit.refunds.filter(r => r.funds === 'completed').reduce((sum,r) => sum+r.quantity,0)
    : visit.canceled_before_ship;
  if (!canceled) return null;
  return <small>发货前已退 {canceled} 件 · {awaitingShipment?'待发':'实际发出'} {(visit.purchased_units??visit.quantity)-canceled} 件</small>;
}

import {WiringReceipt} from './display-plan';

function CardFeedback({api,cid,stage,subject,label}) {
  const target=useRef(null), voted=useRef(false);
  const [choice,setChoice]=useState(null), [saving,setSaving]=useState(false), [error,setError]=useState('');
  const path='/v1/store/visits/'+cid+'/observation';
  useEffect(()=>{
    let alive=true;
    const observer=new IntersectionObserver(entries=>{
      if(!entries.some(entry=>entry.isIntersecting))return;
      observer.disconnect();
      api(path,{stage,subject}).then(row=>{
        if(alive&&!voted.current)setChoice(row.choice);
      }).catch(()=>{}); // A failed view receipt must not interrupt an order.
    });
    observer.observe(target.current);
    return ()=>{alive=false;observer.disconnect();};
  },[api,path,stage,subject]);
  async function rate(value){
    setSaving(true);setError('');
    try {const row=await api(path,{stage,subject,choice:value});voted.current=true;setChoice(row.choice);}
    catch {setError('评价暂未保存，可以重试。');}
    finally {setSaving(false);}
  }
  return <details ref={target} className="reply-feedback"><summary>评价{label}</summary>
    <small>这些信息足够让您相信{label}吗？</small>
    {[['trust','我信得过'],['verify','还想再核实']].map(([v,text])=>
      <button type="button" className="option" key={v} disabled={saving} aria-pressed={choice===v} onClick={()=>rate(v)}>{text}</button>)}
    {error&&<small role="alert">{error}</small>}</details>;
}

export function OrderPanel({api,visit:v,products,suggested,onUpdate,send,busy,saving,setSaving}){
  const [product,setProduct]=useState(v.product),[option,setOption]=useState(v.option),[qty,setQty]=useState(v.quantity);
  const [error,setError]=useState('');
  const [extras,setExtras]=useState([]), [quote,setQuote]=useState(null);
  const [addSku,pickExtra]=useState(''), [addOption,pickOption]=useState('');
  function addExtra(){
    const next=products[addSku];
    if(!next || !addOption || extras.length>=12)return;
    setExtras([...extras,{product:addSku,option:addOption,quantity:1}]);
    setQuote(null);pickExtra('');pickOption('');
  }
  const routeDialog=useRef(null);
  const routeRequest=useRef(null);
  const [route,setRoute]=useState(null);
  useEffect(()=>()=>routeRequest.current?.abort(),[v.conversation_id]);
  async function routeReview(parcel){
    routeRequest.current?.abort();
    const request=new AbortController();
    routeRequest.current=request;
    const status=parcel===v.package?v.carrier:v.replacements?.find(r=>r.package===parcel)?.status;
    const update=fields=>{if(!request.signal.aborted)setRoute({parcel,status,...fields});};
    update({notice:'正在查询包裹各站扫描…'});
    if(!routeDialog.current.open)routeDialog.current.showModal();
    try {
      const url='/v1/store/visits/'+v.conversation_id+'/route?package='+encodeURIComponent(parcel);
      const decision=await readWithRetry(signal=>api(url,undefined,{},signal),request.signal,
        ()=>update({notice:'站点记录暂时没有返回，正在重查。'}));
      update({decision});
    } catch(e) {
      update({notice:canRetryRead(e)?'暂时查不到新的站点记录，可稍后继续查询这个包裹。':e.message,retry:canRetryRead(e)});
    }
  }
  const item=products?.[product], paid=!!v.order_ref;
  const stockLimit=Math.min(5,item?.stock?.[option]??0);
  const pending=useRef(Promise.resolve());
  function select(nextProduct,nextOption,nextQty){
    nextQty=Math.min(nextQty,Math.max(1,products[nextProduct].stock?.[nextOption]??0));
    setQuote(null);pickExtra('');pickOption('');setExtras(prev=>prev.filter(x=>x.product!==nextProduct));
    setProduct(nextProduct);setOption(nextOption);setQty(nextQty);setError('');
    pending.current=pending.current.then(()=>api('/v1/store/visits/'+v.conversation_id+'/selection',
      {product:nextProduct,option:nextOption,quantity:nextQty})).catch(e=>setError(e.message));
  }
  async function checkout(){
    setSaving(true);setError('');
    try{
      await pending.current;
      const base='/v1/store/visits/'+v.conversation_id, body={product,option,quantity:qty,extras};
      if(extras.length&&!quote){setQuote(await api(base+'/quote',body));return;}
      onUpdate(await api(base+'/checkout',{...body,quote_id:quote?.quote_id}));
    }
    catch(e){setQuote(null);setError(e.message);}finally{setSaving(false);}
  }
  const ask=text=>send({text});
  const feedback=(stage,subject,label)=><CardFeedback key={[v.conversation_id,stage,subject].join('/')}
    api={api} cid={v.conversation_id} stage={stage} subject={subject} label={label}/>;
  return <div className="order-panel"><a className="back-link" href="/"><ChevronLeft size={15}/> 我的店铺</a>
    {item&&<img className="order-product-image" src={item.option_images?.[option]||item.image} alt={item.title}/>}<small>{shopName[v.merchant]}</small><h2>{paid?v.label:item?.title||'原选商品已下架'}</h2>
    {v.shopping_brief?.basket&&<WiringReceipt quote={v.shopping_brief.basket}/>}
    {v.shopping_brief?.solution&&<WiringReceipt quote={v.shopping_brief.solution}/>}
    {v.shopping_brief?.purpose&&!v.shopping_brief.solution&&<details className="purchase-brief"><summary>查看最初选购记录</summary><p>{v.shopping_brief.purpose} · {v.shopping_brief.budget_yuan?v.shopping_brief.budget_yuan+' 元以内':'不限预算'} · {products[v.shopping_brief.product]?.title} {v.shopping_brief.option}</p>{v.shopping_brief.compared?.length>0&&<p>比较过 {v.shopping_brief.compared.map(k=>products[k]?.title).join('、')}</p>}{v.shopping_brief.device_result&&<p>{v.shopping_brief.device_setup?.join(' · ')}。{v.shopping_brief.device_result}</p>}{v.shopping_brief.reference_cm&&<p>参考成衣{v.shopping_brief.reference_dimension} {v.shopping_brief.reference_cm} cm</p>}</details>}
    {!paid?<><p>向店员咨询后，可以在这里调整购买选择。</p><label>商品<select aria-label="商品" value={product} disabled={saving} onChange={e=>select(e.target.value,products[e.target.value].default_option,qty)}>{!item&&<option value={product} disabled>原选商品已下架</option>}{Object.entries(products).map(([k,p])=><option key={k} value={k}>{p.title}</option>)}</select></label>
    {item?<><fieldset className="order-variants"><legend>{item.measurements?'尺码':'款式'}</legend>
      {item.options.map(o=><button type="button" key={o} aria-pressed={option===o} disabled={saving||!(item.stock?.[o]>0)}
        onClick={()=>select(product,o,qty)}>{item.option_colors?.[o]||o}</button>)}
    </fieldset>
    <div className="order-quantity"><span>数量</span><div role="group" aria-label="数量">
      <button type="button" aria-label="减少一件" disabled={saving||qty<=1} onClick={()=>select(product,option,qty-1)}><Minus size={14}/></button>
      <output aria-live="polite">{qty}</output>
      <button type="button" aria-label="增加一件" disabled={saving||qty>=stockLimit} onClick={()=>select(product,option,qty+1)}><Plus size={14}/></button>
    </div></div>
    {suggested && products[suggested.sku]?.options.includes(suggested.size) && (suggested.sku!==product || suggested.size!==option) &&
      <button disabled={saving} onClick={()=>select(suggested.sku,suggested.size,qty)}>采用刚核对的{products[suggested.sku].title} · {suggested.size}</button>}
    {v.merchant==='electronics'&&<fieldset disabled={saving}><legend>同单购买</legend>
      {extras.map(x=><p key={x.product}>{products[x.product].title} · {x.option} × {x.quantity}
        <button onClick={()=>{setExtras(extras.filter(i=>i!==x));setQuote(null)}}>移除</button></p>)}
      <select aria-label="同单商品" disabled={extras.length>=12} value={addSku} onChange={e=>{pickExtra(e.target.value);const p=products[e.target.value];pickOption(p?.options.find(o=>p.stock[o]>0)||'')}}>
        <option value="">选择另一件商品</option>{Object.entries(products).filter(([k])=>k!==product&&!extras.some(x=>x.product===k)).map(([k,p])=><option key={k} value={k}>{p.title}</option>)}</select>
      {addSku&&<><select aria-label="同单商品规格" value={addOption} onChange={e=>pickOption(e.target.value)}>{products[addSku].options.map(o=><option key={o} disabled={!products[addSku].stock[o]}>{o}</option>)}</select>
      <button disabled={!addOption} onClick={addExtra}>加入本单</button></>}
    </fieldset>}
    {quote&&<WiringReceipt quote={quote}/>}
    {quote?.available&&feedback('quote',quote.quote_id,'这份报价')}
    {!extras.length&&stockLimit>0&&<><small>单价 {money(item.cents)}</small>{feedback('item_price',product,'这款商品的标价')}</>}
    <button className="primary order-pay" disabled={saving||qty>stockLimit||!!addSku||quote?.available===false} onClick={checkout}><CreditCard size={17}/>{saving?'正在提交…':qty>stockLimit?'库存不足':extras.length&&!quote?'核对同单价格与优惠':'确认支付 '+money(quote?.paid??qty*item.cents)}</button>
    </>:<p>请选择店内其他在售商品，或继续咨询原商品。</p>}
    <button disabled={busy} onClick={()=>ask('我有到货时间要求，这几款哪件能先到？')}>比较到货时间</button>
    {item?.question && <button disabled={busy} onClick={()=>ask(item.question.replaceAll('{option}',option))}>{item.question_label}</button>}</>:<>
    <div className="order-summary"><strong>{v.fulfillment==='unshipped' && v.refunds.filter(r=>r.funds==='completed').reduce((n,r)=>n+r.quantity,0)===(v.purchased_units??v.quantity)?'已撤单':stateName[v.fulfillment]}</strong><small>订单 {v.order_ref}</small><span>{v.purchased_units??v.quantity} 件 · 实付 {money(v.paid_cents??v.unit_cents*v.quantity)}</span>
    <FulfillmentQuantity visit={v}/>
    {v.package && <small>包裹 {v.package} · {v.carrier}</small>}</div>
    {feedback('payment',v.order_ref,'这份付款明细')}
    {v.package&&<><button onClick={()=>routeReview(v.package)}>查看各站停留与时效</button>
      <dialog className="buyer-route-dialog" ref={routeDialog} aria-label="包裹各站时效" onClose={()=>{if(!routeDialog.current?.open)routeRequest.current?.abort();}}>
        <header><b>{route?.parcel} · 各站时效复核</b><button onClick={()=>routeDialog.current.close()}>关闭线路详情</button></header>
        {route?.decision?<><DecisionCard decision={route.decision}/>{feedback('shipment',route.parcel,'这份物流判断')}</>:
          <>{route?.status&&<p>订单页最近记录：{route.status}</p>}<p role="status">{route?.notice}</p>
          {route?.retry&&<button onClick={()=>routeReview(route.parcel)}>继续查询这个包裹</button>}</>}
      </dialog></>}
    {v.replacements?.map(r=><div className="order-receipt" key={r.ref}><b>售后补寄 · {r.status}</b><small>{r.label} × 1 · 工单 {r.ref}</small>{r.package&&<button onClick={()=>routeReview(r.package)}>追踪补寄包裹 {r.package}</button>}</div>)}
    <button disabled={busy} onClick={()=>ask('查订单 '+v.order_ref+' 的物流')}>查这笔订单的物流</button>
    <button disabled={busy} onClick={()=>ask('订单 '+v.order_ref+' 我想退货，应该怎么办？')}>核对退换条件</button>
    {v.fulfillment==='unshipped'&&!v.picking_at&&<button disabled={busy} onClick={()=>ask(v.order_ref+' 发货前能修改规格吗？')}>修改发货规格</button>}
    {v.fulfillment==='unshipped'&&<button disabled={busy} onClick={()=>ask('订单 '+v.order_ref+' 帮我催发货')}>催发货</button>}
    {v.refunds.map(r=><div className="order-receipt" key={r.id}><b>{refundLabel(r)} · {money(r.amount)}</b><small>{r.reason && (r.reason+" · ")}{r.ref || '申请已登记'}</small>
      {feedback('refund',r.id,'这份退款回执')}
      <a href={'/?view=profile#refund-'+r.id}>查看退款回执与办理选项</a>{r.return_parcel&&<small>退件 {r.return_parcel}{r.received_at?' · 商家已签收':''}</small>}
      {r.after==='awaiting_return'&&!r.return_parcel&&<button onClick={()=>api('/v1/store/visits/'+v.conversation_id+'/returns/'+r.id,{}).then(onUpdate).catch(e=>setError(e.message))}>寄回商品</button>}</div>)}
    <OrderEvents visit={v}/></>}
    {v.tickets.map(t=><div key={t.id} className="order-receipt"><b>{t.phase==='resolved'?'工单已办结':'人工工单'} · {t.ref}</b>{t.result && <p>{t.result}</p>}
      {feedback('complaint',t.ref,'这份工单记录')}
</div>)}
    {error&&<p role="alert">{error}</p>}</div>;
}

export function OrderOperations({api}){
  const url=new URLSearchParams(location.search);
  const shop=Object.hasOwn(shopName,url.get('shop'))?url.get('shop'):'apparel';
  const [selected,setSelected]=useState(url.get('order') || '');
  const [rows,setRows]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const gen=useRef(0);
  const [history,setHistory]=useState(null);
  const request=(path,body)=>api(path,body,{'X-Knowledge-Shop':shop});
  async function refresh(g=gen.current){
    const next=await request('/v1/merchant/store/orders');
    if(g===gen.current)setRows(next);
  }
  useEffect(()=>{const g=++gen.current;setRows(null);setError('');
    refresh(g).catch(e=>{if(g===gen.current)setError(e.message);});
    return ()=>{gen.current++;};},[shop]);
  const task=url.get('task');
  const visible=task?rows?.filter(row=>merchantTask(row)===task):rows;
  const v=selected?visible?.find(row=>row.order_ref===selected):visible?.[0];
  useEffect(()=>{setHistory(null);},[v?.order_ref,shop]);
  useEffect(()=>{if(rows===null)return;
    const timer=setInterval(()=>refresh().catch(e=>setError(e.message)),2400);return ()=>clearInterval(timer);},[shop,rows===null]);
  async function act(path,action,step){setBusy(true);setError('');
    try{await request('/v1/merchant/store/orders/'+v.order_ref+'/'+path,{action,expected_step:step});await refresh();}
    catch(e){setError(e.message);}finally{setBusy(false);}}
  return <main className="store-page"><div className="store-header"><div><small>商户工作台</small><h1>订单与售后</h1></div>
    <span>{shopName[shop]}</span></div>
    {error && <p role="alert">{error}</p>}<div className="ops-grid"><div className="ops-list"><h2>{task || '订单队列'}</h2>{task&&<a href={linkTo('operations',shop)}>查看全部订单</a>}<button onClick={()=>refresh().catch(e=>setError(e.message))}>刷新订单</button>
    {visible?.map(r=><button aria-pressed={r.order_ref===v?.order_ref} key={r.order_ref} onClick={()=>setSelected(r.order_ref)}><b>{r.order_ref}</b><small>{r.label} · {status(r)}</small></button>)}</div>
    <div className="ops-detail">{v?<><small>{shopName[shop]} · {v.order_ref}</small><h2>{v.label}</h2>{v.shopping_brief?.solution&&<WiringReceipt quote={v.shopping_brief.solution}/>}<p>{v.purchased_units??v.quantity} 件 · 实付 {money(v.paid_cents??v.quantity*v.unit_cents)} · {stateName[v.fulfillment]}</p>
    <FulfillmentQuantity visit={v}/>
    {v.package&&<p><Truck size={16}/> {v.package} · {v.carrier}</p>}
    {v.fulfillment==='unshipped'&&!v.picking_at&&!v.refunds.length&&<button disabled={busy} onClick={()=>act('fulfillment','pick')}>开始拣货</button>}{v.picking_at&&v.fulfillment==='unshipped'&&<p>仓库正在拣货</p>}
    {v.fulfillment==='unshipped' && !v.refunds.some(r=>r.after!=='rejected'&&r.status!=='rejected'&&r.funds!=='completed') && (v.purchased_units??v.quantity)>v.refunds.filter(r=>r.funds==='completed').reduce((n,r)=>n+r.quantity,0) && <button disabled={busy} className="primary" onClick={()=>act('fulfillment','ship')}>确认发货</button>}
    <h3>售后申请</h3>{!v.refunds.length && <p>买家确认申请后，金额和审核操作会出现在这里。</p>}
    {v.replacements?.map(r=><div className="order-receipt" key={r.ref}><b>补寄 · {r.label} × 1</b><small>{r.ref} · {r.status} {r.package}</small>
      {!r.delivered&&<button disabled={busy} onClick={()=>act('replacements/'+r.ref,r.package?'scan':'ship',r.step)}>{r.package?'模拟下一站承运扫描':'发出补寄商品'}</button>}</div>)}
    {v.refunds.map(r=><div className="order-receipt" key={r.id}><b>{refundLabel(r)} · {money(r.amount)}</b><small>{r.reason && (r.reason+" · ")}{r.ref || '正在获取渠道回执'}</small>
    {r.after==='under_review'&&<>{r.method==='return_refund'&&<button disabled={busy} onClick={()=>act('refunds/'+r.id,'awaiting_return')}>要求寄回商品</button>}{r.method!=='return_refund'&&<button disabled={busy} onClick={()=>act('refunds/'+r.id,'approved')}>同意退款</button>}<button disabled={busy} onClick={()=>act('refunds/'+r.id,'rejected')}>拒绝退款</button></>}
    {r.return_parcel&&<small>退件 {r.return_parcel}{r.received_at?' · 已签收':''}</small>}
    {r.after==='awaiting_return' && r.return_parcel && <button disabled={busy} onClick={()=>act('refunds/'+r.id,r.received_at?'approved':'receive')}>{r.received_at?'同意退款':'确认收到退件'}</button>}
    </div>)}
    <h3>关联服务</h3>{v.tickets.map(t=><a key={t.id} className="order-operator" href={linkTo('desk',shop)+'&case='+t.id}>{t.ref} · {t.result || '查看工单'} →</a>)}
    <button onClick={()=>request('/v1/merchant/store/orders/'+v.order_ref+'/service').then(data=>setHistory({order:v.order_ref,...data})).catch(e=>setError(e.message))}>查看本单接待记录</button>
    {history?.order===v.order_ref && <div className="review-thread">{history.messages.length===0?<p>本单还没有客服消息。</p>:<details open><summary>{history.messages.length} 条接待记录</summary>{history.messages.map(m=><div key={m.seq}><b>{({buyer:'买家',human:'坐席',agent:'店员',notice:'服务通知'})[m.role]}</b>　{m.text}<DecisionCard decision={m.decision}/></div>)}</details>}
    {history.sources.map(s=><a key={s.id} href={'/?view=releases&shop='+shop+'&order='+v.order_ref+'&source_case='+s.id}>用本次咨询运行配对评测 · {s.question} →</a>)}</div>}
    <OrderEvents visit={v}/></>:<p>{rows===null?'正在加载订单…':task?'当前没有'+task+'的订单。':selected?'当前店铺找不到指定订单。':'本店还没有购买记录。'}</p>}</div></div></main>;
}
