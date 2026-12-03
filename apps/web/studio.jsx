import React,{useState} from 'react';
import {ArrowRight,BookOpen,Check,CircleHelp,Headphones,LayoutGrid,LoaderCircle,MessageCircle,
  Package,PackageSearch,PlugZap,Route,Ruler,ShoppingBag,Sparkles,Store,Ticket,Truck,Workflow} from 'lucide-react';

export const catalog={
  fit:{name:'选款与改码',shop:'apparel',buyer:'buyer-a',role:'买家',icon:Ruler,
    intro:'对比两张尺码表，再用日常说法调整其中一款。',steps:['比较两款袖长','用口语调整尺码','核对改码结果']},
  refund:{name:'查物流，退一件商品',shop:'apparel',buyer:'buyer-a',role:'买家',icon:PackageSearch,
    intro:'从包裹查到订单行，核对实付金额，再确认退款申请。',steps:['定位包裹','试算一件退款','确认申请','查询售后回执']},
  device:{name:'确认设备能否快充',shop:'electronics',buyer:'buyer-a',role:'买家',icon:PlugZap,
    intro:'选手机型号、补充线材，查到有原表依据的兼容结果。',steps:['咨询快充','补全设备与线材','查看兼容结果']},
  complaint:{name:'接手一张空包工单',shop:'apparel',buyer:'buyer-b',role:'坐席',icon:Headphones,
    intro:'从买家的签收争议进入坐席台，核对包裹并回复。',steps:['查看订单包裹','报告空包','坐席接手','查看处理结果']},
  improve:{name:'按买家偏好调整接待',shop:'apparel',role:'商户',icon:Workflow,
    intro:'用同一道买家问题比较两个版本，看何时追问、何时直接查表。',steps:['运行配对评测','比较候选','决定是否采用']},
};
export const shopName={apparel:'青岚服饰',electronics:'数码配件店'};
const areas=[['home','买家店铺',ShoppingBag],['operations','订单履约',Truck],['desk','坐席工单',Headphones],
  ['releases','商户运营',Store],['knowledge','资料库',BookOpen]];
const urlFor=id=>{
  const shop=new URLSearchParams(location.search).get('shop');
  return id==='home'?'/':'/?view='+id+(shop?'&shop='+encodeURIComponent(shop):'');
};
export function StudioNav({page}){
  const [open,setOpen]=useState(false);
  return <div className="studio-nav"><div className="nav-inner">
    <a className="wordmark" href="/"><span className="studio-mark"><ShoppingBag size={21}/></span>织答 <span>Service Studio</span></a>
    <nav aria-label="工作区导航">{areas.map(([id,name,Icon])=><a key={id} href={urlFor(id)}
      aria-current={(page===id || (id==='home'&&page==='order'))?'page':undefined}><Icon size={16}/>{name}</a>)}</nav>
    <button className="nav-help" aria-label="使用帮助" aria-expanded={open} onClick={()=>setOpen(!open)}><CircleHelp size={19}/></button>
    {open && <div className="help-pop"><b>从一件商品开始</b><p>先问店员，再按选定规格购买。在「我的购买与咨询」可以找回原订单、售后回执和坐席答复。</p><a href="/?view=studio">打开单项功能练习 <ArrowRight size={14}/></a></div>}
  </div></div>;
}
export const lastKey='service-studio.last-journey.v1';
export function remember(run){try{localStorage.setItem(lastKey,JSON.stringify(run));}catch{}}
function previous(){try{return JSON.parse(localStorage.getItem(lastKey));}catch{return null;}}
export function journeyUrl(id,c){return '/?view=buyer&demo='+id+'&c='+encodeURIComponent(c);}
export async function launch(api,id,key){
  const s=catalog[id];
  if(id==='improve'){location.assign('/?view=releases&shop=apparel&demo=improve');return;}
  await api('/v1/demo/session',{merchant:s.shop,buyer:s.buyer});
  const run=await api('/v1/demo/journeys',{scenario:id,client_event_id:key});
  remember(run);location.assign(journeyUrl(id,run.conversation_id));
}
function CardArt({id}){
  if(id==='refund')return <div className="card-art package-art" aria-hidden="true"><span className="art-route"/><div className="parcel"><Package size={60} strokeWidth={1.2}/></div><div className="mini-label"><Truck size={12}/> 运输中</div></div>;
  if(id==='device')return <div className="card-art device-art" aria-hidden="true"><div className="phone-model"><i/><b>ϟ</b></div><div className="power-block"><PlugZap size={27}/></div><div className="cable-line"/></div>;
  if(id==='complaint')return <div className="card-art ticket-art" aria-hidden="true"><div className="paper-back"/><div className="paper-front"><Ticket size={19}/><i/><i/></div><div className="mini-label"><Headphones size={12}/> 人工接待</div></div>;
  return <div className="card-art flow-art" aria-hidden="true"><div className="flow-wire"/><div className="flow-node"><Route/></div><div className="flow-node"><Check/></div></div>;
}
export function StudioHome({api}){
  const [filter,setFilter]=useState('全部'),[busy,setBusy]=useState(''),[error,setError]=useState('');
  const [last]=useState(previous),[keys]=useState(()=>({}));
  async function begin(id){
    if(busy)return;
    setBusy(id);setError('');
    try{keys[id]??=crypto.randomUUID();await launch(api,id,keys[id]);}catch(e){setError(e.message);setBusy('');}
  }
  async function resume(){
    const s=catalog[last.scenario];setBusy('resume');setError('');
    try{await api('/v1/demo/session',{merchant:s.shop,buyer:s.buyer});location.assign(journeyUrl(last.scenario,last.conversation_id));}
    catch(e){setError(e.message);setBusy('');}
  }
  return <main className="studio-home">
    <div className="home-heading"><div><h1>服务体验中心</h1><p>选一个真实办理场景，跟着买家、坐席和商户走完全程。</p></div>
      {last && catalog[last.scenario] && <button disabled={!!busy} onClick={resume}>继续上次的{catalog[last.scenario].name}<ArrowRight size={15}/></button>}</div>
    {error && <p role="alert">{error}</p>}
    <div className="featured">
      <div className="feature-copy"><span className="feature-kicker"><Sparkles size={15}/> 推荐从这里开始</span>
        <h2>陪买家选对尺码</h2><p>先比较常规款与联名款的袖长，再让 DeepSeek 听懂一句“换成 L”。每个尺寸都能回到原表核对。</p>
        <button className="primary" disabled={!!busy} onClick={()=>begin('fit')}>{busy==='fit'?<LoaderCircle className="spin"/>:<MessageCircle/>} 开始选码演示 <ArrowRight/></button>
        <small><Store size={14}/> 青岚服饰 <i/> 买家视角</small></div>
      <div className="feature-photo"><img src="/media/size-studio.webp" alt="钴蓝与米白两款针织上衣，衣领旁搭着量衣尺"/></div>
    </div>
    <div className="shelf-title"><div><h2>更多办理场景</h2><p>店铺、订单和咨询资料已为你准备好。</p></div>
      <div className="filters" aria-label="筛选演示角色">{['全部','买家','坐席','商户'].map(f=><button key={f} aria-pressed={filter===f} onClick={()=>setFilter(f)}>{f}</button>)}</div></div>
    <div className="scenario-grid">{Object.entries(catalog).filter(([id,s])=>id!=='fit' && (filter==='全部'||filter===s.role)).map(([id,s])=>
      <button key={id} className={'scenario tile-'+id} onClick={()=>begin(id)} disabled={!!busy}>
        <CardArt id={id}/><div className="tile-body"><small>{s.role}视角 · {shopName[s.shop]}</small><h3>{s.name}</h3><p>{s.intro}</p>
          <span className="tile-link">{busy===id?'正在准备':'进入场景'} <ArrowRight size={15}/></span></div></button>)}</div>
    <div className="home-foot"><span><span className="local-dot"/> 本地模拟店铺</span><span>演示订单与售后申请均在本机办理</span></div>
  </main>;
}

export function ProgressList({steps,index}){
  return <ol className="step-list">{steps.map((s,i)=><li key={s} className={i<index?'done':i===index?'current':''}
    aria-current={i===index?'step':undefined}><span>{i<index?<Check size={13}/>:i+1}</span>{s}</li>)}</ol>;
}
