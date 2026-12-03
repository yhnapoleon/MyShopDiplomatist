import './care.css';
import React,{useEffect,useRef,useState} from 'react';
import {ArrowUpRight,Check,ChevronDown,Clock3,Headphones,MessageCircle,Package,RotateCcw,SlidersHorizontal,Truck} from 'lucide-react';

const icons={'在途包裹':Truck,'等待发货':Package,'售后待办':RotateCcw,'换货待办':RotateCcw,'选购咨询':Headphones};
export function ServiceFocus({api,shop}){
  const [data,set]=useState(null),[selected,select]=useState(''),[open,expand]=useState(false),[error,report]=useState(''),[busy,lock]=useState(false);
  const pending=useRef(null);
  async function refresh(){set(await api('/v1/buyer/home'));}
  async function openCard(e,card){
    if(!card.features.includes('shipping')||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
    e.preventDefault();
    if(busy)return;
    lock(true);report('');
    const target=new URL(card.href,location.origin), order=target.searchParams.get('order'), parcel=target.searchParams.get('parcel');
    if(pending.current?.card!==card.id)pending.current={card:card.id,start:crypto.randomUUID(),turn:crypto.randomUUID()};
    const keys=pending.current;
    try{
      const c=await api('/v1/conversations',{client_event_id:keys.start});
      await api('/v1/conversations/'+c.conversation_id+'/messages',{client_event_id:keys.turn,text:order+' '+parcel+' 查看完整物流路线'});
      target.searchParams.set('c',c.conversation_id);
      location.assign(target.pathname+target.search);
    }catch(err){report(err.message);lock(false);}
  }
  useEffect(()=>{
    let live=true;
    const load=()=>api('/v1/buyer/home').then(d=>{if(live)set(d);}).catch(e=>{if(live)report(e.message);});
    load();
    const timer=setInterval(()=>{if(!document.hidden&&!open)load();},12000);
    window.addEventListener('focus',load);
    return ()=>{live=false;clearInterval(timer);window.removeEventListener('focus',load);};
  },[shop,open]);
  async function choose(action,card=''){
    lock(true);try{await api('/v1/buyer/home/preferences',{action,card});select('');expand(false);await refresh();report('');}catch(e){report(e.message);}finally{lock(false);}
  }
  const card=data?.cards.find(x=>x.id===selected)||data?.cards[0],Icon=icons[card?.kind]||MessageCircle;
  return <section className="focus-shell" aria-label="当前服务">{error&&<p role="alert">{error}</p>}{!card?<p role="status">正在读取订单和服务进展…</p>:<>
    <article className="focus-card" data-kind={card.kind}>
      <div className="focus-top"><span><Icon size={17}/>{card.kind}</span><button aria-label="首页显示设置" aria-expanded={open} onClick={()=>expand(!open)}><SlidersHorizontal size={17}/></button></div>
      <div className="focus-body">{card.meta&&<small>{card.meta}</small>}<h2>{card.title}</h2><p>{card.detail}</p>{card.stops?.length>0&&<ol className="focus-route" aria-label="包裹经过的站点">{card.stops.map((stop,i)=><li key={i} data-done={stop.done}><i/>{stop.name}</li>)}</ol>}</div>
      <div className="focus-foot"><a aria-busy={busy} onClick={e=>openCard(e,card)} href={card.href}>{card.label} <ArrowUpRight size={16}/></a><small>{card.reason}</small></div>
    </article>
    {open&&<div className="focus-settings"><strong>首页显示</strong><button disabled={busy} onClick={()=>choose(data.preferences.standard?'adaptive':'standard')}>{data.preferences.standard?'按当前进展排序':'使用标准首页'}</button>
      {card.id!=='shop'&&<><button disabled={busy} onClick={()=>choose('pin',card.id)}>置顶此单</button><button disabled={busy} onClick={()=>choose('hide',card.id)}>收起一天</button></>}<button disabled={busy} onClick={()=>choose('reset')}>恢复默认排序</button></div>}
    {data.cards.length>1&&<label className="focus-switch"><Clock3 size={14}/><span>切换事项</span><select aria-label="切换当前事项" value={card.id} onChange={e=>select(e.target.value)}>{data.cards.map(c=><option key={c.id} value={c.id}>{c.kind} · {c.meta||c.title}</option>)}</select><ChevronDown size={15}/></label>}
    </>}</section>;
}

export function FastPolicy({api}){
  const [policy,set]=useState(null),[amount,edit]=useState(''),[error,report]=useState('');
  async function load(){const p=await api('/v1/merchant/fast-policy');set(p);edit(String(p.max_cents/100));}
  useEffect(()=>{load().catch(e=>report(e.message));},[]);
  return <details className="work-note"><summary>合作承运商揽收先退 {policy&&' · FR-'+policy.version}</summary>
    <p>限已通过基础退货审核、已预留实付金额且取得合作承运商揽收回执的申请。保存后对新预约生效。</p>
    <form onSubmit={async e=>{e.preventDefault();try{await api('/v1/merchant/fast-policy',{cents:Math.round(Number(amount)*100)});await load();report('已保存');}catch(e){report(e.message);}}}>
    <label>单笔上限（元） <input required type="number" min="0" max="10000" step=".01" value={amount} onChange={e=>edit(e.target.value)}/></label> <button>保存</button></form>{error&&<p role="status">{error}</p>}</details>;
}

export function Pickup({row:r,api,refresh,merchant}){
  const [busy,lock]=useState(false),[error,report]=useState('');
  if(r.method!=='return_refund')return null;
  const limit=(r.fast_limit/100).toFixed(2),under=r.amount>0&&r.amount<=r.fast_limit;
  return <div className="pickup"><details><summary>揽收先退款 · FR-{r.fast_version}</summary><p>本单实付退款 ¥{(r.amount/100).toFixed(2)}，商户单笔授权 ¥{limit}。{under?'金额在授权内。':'按普通退货验收。'}{r.fast_decision|| (r.pickup_scan?'已收到揽收回执。':r.return_parcel?'自行寄回，按普通流程验收。':'须先通过退货审核，取得合作承运商揽收回执后才能先退。')}</p></details>
    {r.booking&&<p><Check size={14}/> {r.pickup_scan?'承运商已揽收':'已预约取件'} · {r.booking}</p>}
    {!merchant&&!r.booking&&!r.return_parcel&&r.after==='awaiting_return'&&<button disabled={busy} onClick={async()=>{lock(true);try{await api('/v1/buyer/refunds/'+r.id+'/pickup',{});await refresh();}catch(e){report(e.message);}finally{lock(false);}}}>预约合作承运商取件</button>}{error&&<p role="alert">{error}</p>}</div>;
}
