import {Collection} from './collection';
import {IdentityMenu} from './identity-menu';
import {ServiceFocus} from './care';
import React, {useEffect, useState} from 'react';
import {ArrowRight, ArrowUpRight, BookOpen, Box, Shirt, BatteryCharging, ChevronRight, CircleCheck, ClipboardList, CreditCard, Headphones, Inbox, Layers, MessageCircle, Package, RotateCcw, SlidersHorizontal, Store, Truck, UserRound} from 'lucide-react';

export const shopNames = {apparel:'青岚服饰', electronics:'数码配件店'};
const merchantPages = [['merchant','工作概览'],['decisions','判断与跟进'],['operations','订单与售后'],['desk','服务工单'],['knowledge','知识库'],['releases','接待策略']];
const buyerPages = [['home','服务首页'],['orders','我的订单'],['messages','消息记录'],['profile','服务档案']];
export const linkTo = (view,shop) => '/?'+new URLSearchParams({view,...(shop?{shop}:{})});
export const orderLink = v => linkTo('order',v.merchant)+'&c='+encodeURIComponent(v.conversation_id);
export const currency = cents => '¥'+(cents/100).toFixed(2);
export const dateLabel = value => value ? new Date(value).toLocaleDateString('zh-CN',{month:'short',day:'numeric'}) : '';
export function refundStatus(r) {
  if(r.funds==='completed') return '已退款';
  if(r.after==='rejected'||r.status==='rejected') return '已拒绝';
  if(r.funds==='processing') return '退款处理中';
  if(r.after==='approved') return '审核通过';
  if(r.after==='awaiting_return') return r.received_at?'退件已签收':r.return_parcel?'退件运输中':'待寄回商品';
  return r.status==='accepted'?'待商家审核':'等待受理';
}
export const fulfillment = {unshipped:'待发货',shipped:'运输中',delivered:'已签收'};
export function visitStatus(v) {
  if(!v.order_ref) return '售前咨询';
  if(v.fulfillment==='unshipped' && v.refunds.filter(r=>r.funds==='completed').reduce((sum,r)=>sum+r.quantity,0)===(v.purchased_units??v.quantity)) return '已撤单';
  return v.refunds.length?refundStatus(v.refunds.at(-1)):fulfillment[v.fulfillment];
}
export function PortalNav({page,account,switchIdentity}) {
  const merchant=merchantPages.some(([id])=>page===id);
  const shop=new URLSearchParams(location.search).get('shop');
  return <div className={'portal-nav '+(merchant?'business':'consumer')}><div className="nav-body">
    <a className="portal-logo" href={linkTo(merchant?'merchant':'home',shop)}><span className="brand-glyph"><Layers size={20}/></span>织答 <span>{merchant?'商户工作台':'买家服务'}</span></a>
    <nav aria-label={merchant?'商户导航':'买家导航'}>{(merchant?merchantPages:buyerPages).map(([id,name])=><a key={id} href={linkTo(id,shop)} aria-current={page===id?'page':undefined}>{name}</a>)}{!merchant&&<a href={linkTo('home',shop)+'#collection'}>逛商品</a>}</nav><IdentityMenu account={account} onSelect={switchIdentity}/>
  </div></div>;
}
function TileLink({href,icon:Icon,title,children,tone=''}) {
  return <a className={'task-link '+tone} href={href}><span className="tile-icon"><Icon size={20}/></span><div><strong>{title}</strong><small>{children}</small></div><ChevronRight size={16}/></a>;
}
function PageTitle({title,shop,onShop,busy,children}) {
  return <div className="page-title"><h1>{title}</h1><div className="context-controls"><label className="shop-switch"><Store size={16}/>{onShop?<select aria-label="店铺" value={shop} disabled={busy} onChange={e=>onShop(e.target.value)}>{Object.entries(shopNames).map(([k,name])=><option key={k} value={k}>{name}</option>)}</select>:<strong>{shopNames[shop]}</strong>}</label>{children}</div></div>;
}
function SectionTitle({title,action}) {return <div className="section-title"><h2>{title}</h2>{action}</div>;}
function Record({href,icon:Icon=Package,title,meta,state,photo}) {
  return <a className="record-row" href={href}><span className="record-icon">{photo?<img className="record-product" src={photo} alt=""/>:<Icon size={18}/>}</span><span><strong>{title}</strong><small>{meta}</small></span>{state&&<em>{state}</em>}<ChevronRight size={15}/></a>;
}
export function BuyerHome({api,page}){
  const [data,setData]=useState(null),[recent,setRecent]=useState([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  async function load() {
    const [shop,history]=await Promise.all([api('/v1/store'),api('/v1/conversations')]);
    setData(shop);setRecent(history.conversations.filter(c=>c.seq>0));
  }
  useEffect(()=>{load().catch(e=>setError(e.message));},[]);
  async function action(fn){setBusy(true);setError('');try{await fn();}catch(e){setError(e.message);}finally{setBusy(false);}}
  const shop=data?.merchant || 'apparel', products=data?.products||{}, visits=data?.visits||[];
  const past=data?.past_orders||[], orders=visits.filter(v=>v.order_ref);
  const change=merchant=>action(async()=>{
    await api('/v1/account/buyer/shop',{merchant});
    location.assign(linkTo(page,merchant));
  });
  const purchase=(product,option,shopping_brief)=>action(async()=>{
    if(data.buyer==='guest'){location.assign(linkTo('buyer',shop)+'&product='+encodeURIComponent(product));return;}
    const v=await api('/v1/store/visits',{product,option,shopping_brief,quantity:1,client_event_id:crypto.randomUUID()});
    location.assign(orderLink(v));
  });
  async function startFinder(purpose,client_event_id,anchor,relation){
    setBusy(true);
    try{
      const {conversation_id}=await api('/v1/store/finder',{purpose,client_event_id,anchor,relation});
      location.assign(linkTo('buyer',shop)+'&c='+conversation_id);
    }catch(e){setBusy(false);throw e;}
  }
  const chat=linkTo('buyer',shop);
  function recentRow(row){
    const v=visits.find(x=>x.conversation_id===row.id);
    return <Record key={row.id} icon={MessageCircle} photo={v&&(products[v.product]?.option_images?.[v.option]||products[v.product]?.image)} title={row.goal || (v?products[v.product]?.title:'店铺咨询') || '店铺咨询'} meta={v?.order_ref || shopNames[shop]} state={v?visitStatus(v):'查看会话'} href={v?orderLink(v):chat+'&c='+row.id}/>;
  }
  return <main className="portal-page buyer-home"><PageTitle title={{orders:'我的订单',messages:'消息记录',home:'服务中心'}[page]} shop={shop} onShop={change} busy={busy||!data}><a className="ask-shop" href={chat}><MessageCircle size={15}/>问客服</a></PageTitle>
    {error && <p role="alert">{error}</p>}{!data?<p role="status">正在读取服务记录…</p>:page==='home'?<>
      <div className="home-lead"><ServiceFocus api={api} shop={shop}/>
      <div className="quick-stack"><TileLink tone={shop==='apparel'?'guide-photo':'tech-guide'} href={chat+'&guide=1'} icon={shop==='apparel'?Shirt:BatteryCharging} title={shop==='apparel'?'衣物洗护指导':'便携充电宝使用排查'}>{shop==='apparel'?'按款式查清洗和晾晒':'按手机和线材核对充电方式'}</TileLink><TileLink href={linkTo('orders',shop)} icon={Package} title="我的订单" tone="mint">查看包裹与售后进度</TileLink><TileLink href={linkTo('messages',shop)} icon={MessageCircle} title="消息记录" tone="peach">继续上次的咨询</TileLink></div></div>
      <Collection api={api} shop={shop} key={shop} products={products} startFinder={startFinder} buy={purchase} busy={busy}/>
      <div><SectionTitle title="最近咨询" action={<a href={linkTo('messages',shop)}>全部 <ArrowRight size={13}/></a>}/><div className="records">{recent.length?recent.slice(0,3).map(recentRow):<Empty icon={Inbox}>还没有咨询记录</Empty>}</div></div>
    </>:page==='orders'?<div className="records">{orders.map(v=><Record key={v.order_ref} href={orderLink(v)} photo={products[v.product]?.option_images?.[v.option]||products[v.product]?.image} title={v.label} meta={v.order_ref+' · '+(v.purchased_units??v.quantity)+' 件'} state={visitStatus(v)}/>)}{past.map(v=><Record key={v.order_ref} title={v.lines.map(l=>l.label).join('、')} meta={v.order_ref+' · '+dateLabel(v.placed_at)} state="查询订单" href={chat+'&order='+encodeURIComponent(v.order_ref)}/>)}{!orders.length&&!past.length&&<Empty icon={Package}>当前店铺暂无订单</Empty>}</div>:<div className="records">{recent.length?recent.map(recentRow):<Empty icon={Inbox}>还没有咨询记录</Empty>}</div>}
  </main>;
}
function Empty({icon:Icon,children}){return <div className="quiet-empty"><Icon size={27}/><span>{children}</span></div>;}
export function merchantTask(v) {
  if(v.replacements?.some(r=>!r.package))return '待发货';
  if(v.refunds.some(r=>r.after==='under_review' || (r.after==='awaiting_return' && r.received_at)))return '待审核';
  if(v.refunds.some(r=>r.after==='awaiting_return'&&r.return_parcel))return '待验收';
  if(v.fulfillment==='unshipped'&&(v.purchased_units??v.quantity)>v.refunds.filter(r=>r.funds==='completed').reduce((n,r)=>n+r.quantity,0)
    && !v.refunds.some(r=>r.after!=='rejected'&&r.status!=='rejected'&&r.funds!=='completed'))return '待发货';
  return null;
}
export function MerchantHome({api}){
  const shop=new URLSearchParams(location.search).get('shop')||'apparel';
  const [rows,setRows]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    let live=true,timer;
    async function refresh(){
      const orders=await api('/v1/merchant/store/orders',undefined,{'X-Knowledge-Shop':shop});
      if(live)setRows(orders);
    }
    async function start(){

      await refresh();
      if(live)timer=setInterval(()=>refresh().catch(e=>setError(e.message)),4000);
    }
    start().catch(e=>{if(live)setError(e.message);});
    return ()=>{live=false;clearInterval(timer);};
  },[shop]);
  const pending=(rows||[]).filter(merchantTask);
  return <main className="portal-page merchant-home"><PageTitle title="工作概览" shop={shop}/>
    {error&&<p role="alert">{error}</p>}
    <div className="business-stats">{[['待发货',Truck],['待审核',CreditCard],['待验收',RotateCcw]].map(([name,Icon])=><a key={name} href={linkTo('operations',shop)+'&task='+name}><span><Icon size={19}/>{name}</span><strong>{rows?pending.filter(v=>merchantTask(v)===name).length:'—'}</strong><ArrowUpRight size={16}/></a>)}</div>
    <div className="home-columns"><div><SectionTitle title="待处理订单" action={<a href={linkTo('operations',shop)}>全部订单 <ArrowRight size={13}/></a>}/><div className="records">{pending.slice(0,8).map(v=><Record key={v.order_ref} href={linkTo('operations',shop)+'&order='+v.order_ref} title={v.label} meta={v.order_ref+' · '+(v.purchased_units??v.quantity)+' 件'} state={merchantTask(v)}/>)}{!pending.length&&<Empty icon={rows?CircleCheck:Inbox}>{rows?'当前没有待处理订单':'正在读取订单…'}</Empty>}</div></div>
    <div><SectionTitle title="店铺服务"/><div className="work-links"><TileLink href={linkTo('decisions',shop)} icon={ClipboardList} title="客服判断与跟进">查看政策依据、处理物流异常和换货</TileLink><TileLink href={linkTo('desk',shop)} icon={Headphones} title="服务工单" tone="mint">领取工单、核实和答复</TileLink><TileLink href={linkTo('knowledge',shop)} icon={BookOpen} title="知识库" tone="peach">商品资料与政策条款</TileLink><TileLink href={linkTo('releases',shop)} icon={SlidersHorizontal} title="接待策略">流程、评测与版本发布</TileLink></div></div></div>
  </main>;
}
export function OrderEvents({visit:v}) {
  if(!v.order_ref)return null;
  const rows=[[ClipboardList,'订单已建立',v.order_ref,v.placed_at]];
  const decisions={approved:'商户已同意退款',rejected:'商户已拒绝退款',awaiting_return:'商户要求寄回商品',funds_processing:'支付渠道处理中',funds_completed:'退款到账'};
  for(const scan of v.scans||[]) rows.push([Truck,scan.status,v.package,scan.at]);
  for(const t of v.tickets){
    rows.push([Inbox,'工单已登记',t.ref,t.created_at]);
    if(t.claimed_at) rows.push([Headphones,'坐席已接手',t.ref,t.claimed_at]);
    if(t.phase==='resolved') rows.push([CircleCheck,'工单已办结',t.ref,t.closed_at]);
  }
  for(const r of v.refunds){
    const receipt=r.ref || '售后申请';
    rows.push([CreditCard,'已提交退款申请',currency(r.amount)+' · '+receipt,r.created_at]);
    if(r.shipped_at)rows.push([Truck,'退件已寄出',r.return_parcel,r.shipped_at]);
    if(r.received_at)rows.push([Package,'商户已收到退件',r.return_parcel,r.received_at]);
    for(const e of r.events||[])if(decisions[e.kind])rows.push([CreditCard,decisions[e.kind],receipt,e.at]);
  }
  rows.sort((a,b)=>(Date.parse(b[3])||0)-(Date.parse(a[3])||0));
  function event([Icon,title,ref,at],index){
    const stamp=at?new Date(at).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}):'';
    return <li key={index}><i><Icon size={14}/></i><div><b>{title}</b><small>{ref}</small></div>{stamp&&<time title={at}>{stamp}</time>}</li>;
  }
  return <div className="event-stack"><h3>办理记录 <span>{rows.length}</span></h3><ol>{rows.slice(0,3).map(event)}</ol>{rows.length>3&&<details><summary>更早的 {rows.length-3} 条记录</summary><ol>{rows.slice(3).map(event)}</ol></details>}</div>;
}
