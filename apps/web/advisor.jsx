import {CheckNodes} from './verification';
import {DecisionPath} from './decision-path';
import {Pickup,FastPolicy} from './care';
import React,{useState,useEffect} from 'react';
import {Layers,ArrowRight,ShieldCheck,MapPin,BookOpen,MessageCircle,Boxes,NotebookPen,PackageCheck} from 'lucide-react';
import boundaries from './route-geography.json';
import './advisor.css';

export function Access({api,merchant,children}) {
  const side=merchant?'merchant':'buyer',url='/v1/account/'+side;
  const [account,setAccount]=useState(null),[error,setError]=useState(''),[retry,setRetry]=useState(0);
  useEffect(()=>{
    let active=true;
    async function enter(){
      const urlState=new URL(location.href);
      let user;
      try {user=await api(url);}
      catch(e){
        if(e.status!==401)throw e;
        const name=merchant?(urlState.searchParams.get('shop')==='electronics'?'digital':'qinglan'):'lin';
        user=await api(url+'/persona',{username:name});
      }
      if(!active)return;
      const requested=urlState.searchParams.get('shop');
      if(!merchant && ['apparel','electronics'].includes(requested) && user.merchant!==requested){
        await api('/v1/account/buyer/shop',{merchant:requested});
        user={...user,merchant:requested};
      }
      if(!active)return;
      urlState.searchParams.set('shop',user.merchant);
      history.replaceState(null,'',urlState);
      setAccount(user);
    }
    enter().catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[url,retry,merchant,api]);
  async function switchIdentity(person){
    const user=await api('/v1/account/'+person.side+'/persona',{username:person.id});
    let shop=user.merchant;
    if(person.side==='buyer' && account.merchant!==shop){
      shop=account.merchant;
      await api('/v1/account/buyer/shop',{merchant:shop});
    }
    const view=person.side==='buyer'?'home':person.id.endsWith('-desk')?'desk':'merchant';
    location.assign('/?'+new URLSearchParams({view,shop}));
  }
  if(error)return <div className="access-loading" role="alert">{error} <button onClick={()=>{setError('');setRetry(n=>n+1);}}>重新进入</button></div>;
  if(!account)return <div className="access-loading" role="status">正在打开服务台…</div>;
  return children(account,switchIdentity);
}

function RouteMap({legs}){
  const nodes=legs.filter(n=>Number.isFinite(n.lon)&&Number.isFinite(n.lat));if(!nodes.length)return null;
  const midLat=nodes.reduce((s,n)=>s+n.lat,0)/nodes.length;
  const ratio=Math.cos(midLat*Math.PI/180),xs=nodes.map(n=>n.lon*ratio),ys=nodes.map(n=>n.lat);
  const west=Math.min(...xs),east=Math.max(...xs),north=Math.max(...ys),south=Math.min(...ys);
  const scale=Math.min(275/Math.max(.05,east-west),106/Math.max(.05,north-south));
  const project=(lon,lat)=>[180+(lon*ratio-(west+east)/2)*scale,83+((north+south)/2-lat)*scale];
  const pts=nodes.map(n=>project(n.lon,n.lat)),actual=pts.filter((_,i)=>nodes[i].at);
  const line=points=>points.map(x=>x.join(',')).join(' ');
  return <figure className="route-map"><svg viewBox="0 0 360 166" role="img" aria-label={'包裹线路，从'+nodes[0].city+'至'+nodes.at(-1).city}>
    <rect width="360" height="166" fill="#dceced"/>{boundaries.map((ring,i)=><polygon key={i} points={line(ring.map(([x,y])=>project(x,y)))} fill="#f1f3e9" stroke="#c4d1c5" strokeWidth="1"/>)}
    <polyline points={line(pts)} fill="none" stroke="#829590" strokeDasharray="5 5" strokeWidth="2.4"/>
    <polyline points={line(actual)} fill="none" stroke="#167c6a" strokeWidth="3.5" strokeLinejoin="round"/>
    {pts.map(([x,y],i)=><circle key={i} cx={x} cy={y} r={i===actual.length-1?6:3.5} fill={nodes[i].at?'#167c6a':'white'} stroke={nodes[i].at?'white':'#78938e'} strokeWidth="1.7"/>)}
    {actual.length>1&&actual.length<nodes.length&&<text x={pts[actual.length-1][0]-8} y={pts[actual.length-1][1]-6} textAnchor="end" fontSize="10" fill="#166b58">当前 · {nodes[actual.length-1].city}</text>}
    {[0,nodes.length-1].map(i=><text key={i} x={pts[i][0]} y={pts[i][1]+(i===0?17:-12)} textAnchor="middle" fontSize="10" fill="#2e544d">{nodes[i].city}</text>)}
    </svg><figcaption>实线为已扫描路段 · 虚线为计划线路<span>Natural Earth</span></figcaption></figure>;
}
export function DecisionCard({decision:d,send,busy,buy}){
  if(!d)return null;
  const trace=d.trace;
  const hasTrace=trace?.version===1 && Array.isArray(trace.objects) && Array.isArray(trace.rules);

  return <section className="decision-card"><header><ShieldCheck size={18}/><strong>{d.title}</strong><small>判断记录</small></header>
    {d.conversation&&send&&<a href={'/?view=buyer&c='+d.conversation}>打开原事项</a>}{send&&d.actions?.map(action=><button key={action} disabled={busy} onClick={()=>send(action)}>{action}</button>)}
    {d.items&&<div className="advice-items">{d.items.map((p,i)=><div key={p.sku+'/'+(p.size||'')}><img className="advice-thumb" src={p.image||'/catalog/'+p.sku+'.webp'} alt={p.title}/><div><small>{!p.eligible?'超出预算':i===0?'优先推荐':'备选'}</small><b>{p.title}{p.size?' · '+p.size+(/^(?:XS|S|M|L|XL|2XL)$/.test(p.size)?' 码':''):''}</b><span>{p.detail}</span>{buy&&<a className="advice-detail" target="_blank" rel="noreferrer" href={'/?view=home&shop='+encodeURIComponent(new URLSearchParams(location.search).get('shop')||'apparel')+'&item='+encodeURIComponent(p.sku)}>查看图文详情 ↗</a>}</div><div><strong>¥{p.price}</strong>{buy&&<button disabled={busy} onClick={()=>buy(p)}>选购</button>}</div></div>)}</div>}
    {d.routes?.map(r=><div className="route-card" key={r.parcel}><h4><MapPin size={15}/> {r.parcel}</h4>{r.items?.length>0&&<p>{r.items.join('、')}</p>}<RouteMap legs={r.legs}/>
      <ol>{r.legs.map((n,i)=><li key={i} data-tone={n.state.includes('超时')||n.state.includes('延误')?'warn':n.at?'done':'next'}><strong>{n.city} · {n.phase}</strong><small>{n.at?.replace('T',' ')||n.state} {n.at?' · '+n.state:''}</small>
        <span>{n.hours!=null?'相邻扫描间隔 '+n.hours+' 小时':i?'尚无实耗':''}{i>0&&n.sla!=null?' / 约定 '+n.sla+' 小时':''}</span>{n.dwell!=null?<span>本站停留 {n.dwell} 小时 · 离站 {n.departed?.replace("T"," ")}</span>:n.holding!=null?<span>距到站已 {n.holding} 小时，尚无离站扫描</span>:n.at&&n.phase!=="签收"?<span>承运商未提供离站时间</span>:null}{n.dwell_sla!=null&&<small data-station={n.dwell_state}>本站目标 {n.dwell_sla} 小时 · {n.dwell_state||'等待到站'}</small>}{n.reason&&<em>{n.reason}</em>}</li>)}</ol>
      {send&&!r.legs.at(-1)?.at&&<button disabled={busy} onClick={()=>send('订单 '+d.order+' '+r.parcel+' 我急用，请帮我催配送')}>标记急件并催配送</button>}{send&&!r.legs.at(-1)?.at&&<button disabled={busy} onClick={()=>send(d.order+' '+r.parcel+' 只跟进这个包裹')}>只跟进这个包裹</button>}</div>)}
    {send&&d.order&&!d.routes?.length&&<button disabled={busy} onClick={()=>send('订单 '+d.order+' 帮我催发货')}>催发货</button>}
    {d.followups?.map(n=><p key={n}>{n}</p>)}
    {!hasTrace && <CheckNodes rules={d.checks} source={d.source}/>}
    {hasTrace?<DecisionPath trace={d.trace} source={d.source}/>:(d.checks?.length||d.source)?<details className="criteria" open={d.title==='售后资格核对'||undefined}><summary>查看判断标准与依据 <span>{d.checks?.length||0} 项</span></summary>
    {d.checks?.map((c,i)=><div className="criterion" key={i}><div><b>{c.title}</b><code>{c.clause}</code></div><p>{c.rule?.replace(/^#+ +/gm,'').trim()}</p><small>本次依据　{c.fact}</small><strong>{c.outcome}</strong></div>)}
    {d.source&&<details className="policy-original"><summary><BookOpen size={14}/> {d.source.title} · {d.source.revision?.slice(0,10)}</summary><pre>{d.source.text}</pre></details>}</details>:null}
    {d.action&&send&&<button disabled={busy} onClick={()=>send(d.action)}>{d.action}</button>}</section>;
}
function EntryForm({label,onSubmit,button}){
  const [value,set]=useState(''),[busy,lock]=useState(false),[err,error]=useState('');
  return <form className="entry-form" onSubmit={async e=>{e.preventDefault();if(!value.trim()||busy)return;lock(true);error('');try{await onSubmit(value);set('');}catch(e){error(e.message);}finally{lock(false);}}}>
    <input aria-label={label} placeholder={label} value={value} onChange={e=>set(e.target.value)} required maxLength={450}/><button disabled={busy||!value.trim()}>{button}</button>{err&&<p role="alert">{err}</p>}</form>;
}
function Exchanges({rows,merchant,api,refresh}){
  return rows.map(r=><section className="work-note" id={'exchange-'+r.id} key={r.id}><small>换货 · {r.order_ref}</small><h3>{r.target} 码 · {r.status}</h3>
    {r.return_ref&&<p>退件单号 {r.return_ref}</p>}{r.replacement_ref&&<p>补发单号 {r.replacement_ref}</p>}
    {!merchant&&r.status==='待寄回'&&<><p>本地退件收件点 · 店铺售后仓（{r.order_ref}）</p><EntryForm label="寄回物流单号" button="登记寄回" onSubmit={async text=>{await api('/v1/buyer/exchanges/'+r.id+'/return',{text});await refresh();}}/></>}
    {merchant&&r.status==='待商家验收'&&<EntryForm label="验收后填写补发单号" button="确认验收并补发" onSubmit={async text=>{await api('/v1/merchant/advisor/exchanges/'+r.id+'/replace',{text});await refresh();}}/>}</section>);
}
function RefundList({rows,merchant,api,refresh}){
  const [err,error]=useState(''),[busy,lock]=useState(false);
  async function update(r,id){lock(true);error('');try{await api('/v1/merchant/store/orders/'+r.order_ref+'/refunds/'+r.id,{action:id});await refresh();}catch(e){error(e.message);}finally{lock(false);}}
  return <>{err&&<p role="alert">{err}</p>}{rows.map(r=>{
    const state=r.funds==='completed'?'已退款':r.funds==='processing'?'支付渠道处理中':r.after==='approved'?'审核通过，等待支付':r.after==='rejected'?'已拒绝':r.return_parcel?(r.received_at?'已验收':'退件已寄回'):({under_review:'已受理',approved:'审核通过',awaiting_return:'待买家寄回'})[r.after]||'等待受理';
    const returns=r.method==='return_refund';
    return <section className="work-note" id={'refund-'+r.id} key={r.id}><small>{r.order_ref} · {r.label}</small><h3>{state} · ¥{(r.amount/100).toFixed(2)}</h3>
      <Pickup row={r} api={api} merchant={merchant} refresh={refresh}/>{r.paid_at&&<p>支付完成 · {new Date(r.paid_at).toLocaleString('zh-CN')} · {r.upstream_ref}</p>}{r.return_parcel&&<p>退件 {r.return_parcel}</p>}{!merchant&&r.after==='awaiting_return'&&!r.return_parcel&&!r.booking&&<EntryForm label="寄回物流单号" button="登记寄回" onSubmit={async text=>{await api('/v1/buyer/refunds/'+r.id+'/return',{text});await refresh();}}/>}
      {merchant&&r.after==='under_review'&&<><button disabled={busy} onClick={()=>update(r,returns?'awaiting_return':'approved')}>{returns?'通知买家寄回':'同意退款'}</button> <button disabled={busy} onClick={()=>update(r,'rejected')}>拒绝申请</button></>}
      {merchant&&r.after==='awaiting_return'&&r.return_parcel&&<button disabled={busy} onClick={()=>update(r,r.received_at?'approved':'receive')}>{r.received_at?'同意退款':'确认退件签收'}</button>}</section>;
  })}</>;
}
export function Profile({api}){
  const [rows,set]=useState([]),[exchanges,setX]=useState([]),[refunds,setR]=useState([]),[freight,setF]=useState([]),[err,error]=useState('');
  async function refresh(){const [p,x,r,f]=await Promise.all([api('/v1/buyer/profile'),api('/v1/buyer/exchanges'),api('/v1/buyer/refunds'),api('/v1/buyer/freight')]);set(p);setX(x);setR(r);setF(f);}
  useEffect(()=>{refresh().catch(e=>error(e.message));const timer=setInterval(()=>refresh().catch(e=>error(e.message)),5000);return()=>clearInterval(timer);},[]);
  return <main className="portal-page advisory-page"><h1>我的服务档案</h1><section><h2><NotebookPen/> 购物偏好</h2><p>客服在下次咨询本店时会参考这些信息。你可以在聊天中说明变化，也可以移除记录。</p>
    {!rows.length&&<p>还没有记录。在咨询时告诉客服你的需求即可。</p>}{rows.map(r=><div className="profile-fact" key={r.field}><span>{r.label}{r.field.startsWith('interest_')?' · 提及 '+r.observations+' 次':''}</span><strong>{r.value}{({height:' cm',weight:' kg',budget:' 元'})[r.field]}</strong><a href={'/?view=buyer&c='+r.source}>来源会话</a><button onClick={async()=>{try{await api('/v1/buyer/profile/'+r.field+'/forget',{});await refresh();}catch(e){error(e.message);}}}>移除</button></div>)}</section>
    <section><h2><PackageCheck/> 我的换货</h2>{!exchanges.length&&<p>暂无换货申请。</p>}<Exchanges rows={exchanges} api={api} refresh={refresh}/></section><section><h2>我的退款</h2>{freight.map(f=><div key={f.id} className="work-note"><small>{f.order_ref} / {f.parcel} · DL-1</small><h3>运费 ¥{(f.amount/100).toFixed(2)} · {f.paid_at?'已退回':'处理中'}</h3><p>凭据 {f.id}</p></div>)}{!refunds.length&&!freight.length&&<p>暂无退款申请。</p>}<RefundList rows={refunds} api={api} refresh={refresh}/></section>{err&&<p role="alert">{err}</p>}</main>;
}
export function AdvisorDesk({api}){
  const [data,set]=useState(null),[err,error]=useState(''),[tab,select]=useState('decisions');
  async function refresh(){set(await api('/v1/merchant/advisor'));}
  useEffect(()=>{refresh().catch(e=>error(e.message));const timer=setInterval(()=>refresh().catch(e=>error(e.message)),6000);return()=>clearInterval(timer);},[]);
  return <main className="portal-page advisory-page"><h1>客服判断与跟进</h1><div className="advisor-tabs">{[['decisions','判断记录'],['followups','物流待办'],['exchanges','换货处理'],['refunds','退款处理']].map(([id,label])=><button key={id} aria-pressed={tab===id} onClick={()=>select(id)}>{label} <b>{data?.[id].length??'—'}</b></button>)}</div>
    {err&&<p role="alert">{err}</p>}{tab==='refunds'&&<FastPolicy api={api}/>}{!data?<p>正在读取接待记录…</p>:!data[tab].length?<div className="work-note">本店暂无{({decisions:'判断记录',followups:'物流待办',exchanges:'换货申请',refunds:'退款申请'})[tab]}。</div>:tab==='decisions'?data.decisions.map(r=><div className="work-note" key={r.conversation_id+':'+r.seq}><small>{r.buyer} · {r.goal} · {new Date(r.accepted_at).toLocaleString('zh-CN')}</small><h3>{r.question||r.goal}</h3><p>{r.answer}</p><DecisionCard decision={r.decision}/></div>):tab==='followups'?data.followups.map(r=><section className="work-note" key={r.id}><small>F-{r.id} · {r.order_ref} · {r.parcel||'待发货'}</small><h3>{r.kind} · {r.status}</h3><p>{r.detail}</p>{r.reply&&<p>上次答复　{r.reply}</p>}{r.status==='待处理'&&<EntryForm label="填写核实结果和下一步安排" button="回复买家" onSubmit={async text=>{await api('/v1/merchant/advisor/followups/'+r.id,{text});await refresh();}}/>}</section>):tab==='refunds'?<RefundList rows={data.refunds} merchant api={api} refresh={refresh}/>:<Exchanges rows={data.exchanges} merchant api={api} refresh={refresh}/>}</main>;
}

