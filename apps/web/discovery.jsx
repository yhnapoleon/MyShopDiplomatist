import React,{useRef,useState} from 'react';
import {ArrowLeft,ArrowRight,Check,ChevronDown,GitCompareArrows,MessageCircle,Plus,RotateCcw,X} from 'lucide-react';

const labels={family:'用途 / 品类',category:'具体品类',cut:'版型',budget:'预算',color:'配色',size:'尺码',season:'季节'};
const titles={family:'想找哪一类？',category:'具体想看哪一类？',cut:'穿起来更喜欢什么版型？',budget:'大约想花多少钱？',color:'偏好哪种配色？',size:'平时穿哪个尺码？',season:'主要想在哪个季节穿？'};

export function Discovery({card,active,blocked,update,onDetails,onAsk,onCompare,children}){
  const [other,setOther]=useState(''),[choosing,setChoosing]=useState(false);
  const rail=useRef(null);
  const {candidates,compared,filters,facets,recommended}=card;
  const comparing=compared.length===2, picking=choosing||compared.length>0;
  const focus=other||(recommended.length||comparing?null:card.next_facet);
  const count=candidates.length;
  const button=(label,change)=><button type="button" key={label} disabled={blocked} aria-label={'移除'+label} onClick={()=>update(change)}>{label}<X size={12}/></button>;
  const choose=(key,value)=>update(key==='budget'?{budget_yuan:Number(value)}:{[key]:value});
  if(!active)return <div className="discovery-history">{card.scene_only?card.purpose:'全店'} · {[...Object.values(filters),card.budget_yuan&&('¥'+card.budget_yuan+'以内')].filter(Boolean).join(' · ')} {count} 款{comparing?' · 已比较 '+card.products.map(p=>p.title).join(' / '):''}</div>;
  return <div className="discovery">
    {card.anchor_item&&<div className="outfit-anchor"><img src={card.anchor_item.image} alt={card.anchor_item.title}/><div><small>{card.relation==='alternative'?'用来比较的原款':'正在找配套的商品'}</small><strong>{card.anchor_item.title}</strong></div><button disabled={blocked} onClick={()=>update({anchor:null})}>返回原清单</button></div>}
    <div className="discovery-filters" aria-label="当前条件">
      {card.purpose==='随便看看'?null:card.scene_only?button(card.purpose,{scene_only:false}):<button disabled={blocked} onClick={()=>update({scene_only:true})}>只看{card.purpose}<Plus size={12}/></button>}
      {Object.entries(filters).map(([k,v])=>button(v,{[k]:null}))}
      {(card.requirements||[]).map(label=>button(label,{requirements:card.requirements.filter(other=>other!==label)}))}
      {card.budget_yuan!==null&&button('¥'+card.budget_yuan+'以内',{budget_yuan:null})}
      {card.excluded.length>0&&<button disabled={blocked} onClick={()=>update({excluded:[]})} title={card.excluded_titles.join('、')}>恢复已略过的 {card.excluded.length} 款<RotateCcw size={12}/></button>}
    </div>
    {(Object.keys(card.saved_tastes||{}).length>0||card.can_save_tastes)&&<div className="discovery-memory">
      {Object.keys(card.saved_tastes||{}).length>0&&<span>已记住 · {Object.values(card.saved_tastes).join(' / ')}</span>}
      {card.can_save_tastes&&<button disabled={blocked} onClick={()=>update({remember_tastes:true})}>记住{Object.values(card.session_tastes).join('、')}偏好</button>}
    </div>}
    {focus&&facets[focus]&&<div className="discovery-question" aria-label="当前追问"><strong>{focus===card.next_facet?card.question:titles[focus]}</strong>
      <div className="discovery-options">{Object.entries(facets[focus]).map(([v,n])=><button disabled={blocked} key={v} onClick={()=>choose(focus,v)}>{focus==='budget'?'¥'+v+' 以内':v}<small>{n}</small></button>)}
        <button className="skip" disabled={blocked} onClick={()=>update({skip:focus})}>暂不限定</button></div></div>}
    {!count&&card.empty_reason&&<p className="compare-hint">{card.empty_reason}</p>}
    {!count&&Boolean(card.recovery?.length)&&<div className="discovery-question" aria-label="调整筛选条件"><strong>{card.empty_reason?'重新挑选':'只改一项，哪些款会回来？'}</strong>
      <div className="discovery-options">{card.recovery.map(r=><button key={r.label} disabled={blocked} onClick={()=>update(r.change)}>{r.label}<small>{r.count} 款</small></button>)}</div></div>}
    {count>0&&<>
      <div className="shelf-heading"><strong>{recommended.length?'推荐先看':'可选商品'}</strong><small>{recommended.length&&count>recommended.length?recommended.length+' 款优先 · 共 '+count+' 款':count+' 款'}</small>
        {count>1&&<select aria-label="商品排序" value={card.sort||'match'} disabled={blocked} onChange={e=>update({sort:e.target.value})}><option value="match">推荐顺序</option><option value="price_asc">价格从低到高</option><option value="sales_desc">示例销量优先</option></select>}
        {count>1&&<div className="rail-arrows">{[-1,1].map(dir=><button key={dir} aria-label={dir<0?'向前浏览':'向后浏览'} onClick={()=>rail.current.scrollBy({left:dir*rail.current.clientWidth*.8,behavior:'smooth'})}>{dir<0?<ArrowLeft size={15}/>:<ArrowRight size={15}/>}</button>)}</div>}
      </div>
      <div className="discovery-rail" ref={rail} role="region" aria-label="候选商品" tabIndex={0}>
        {candidates.map(p=>{const picked=recommended.includes(p.sku),checked=compared.includes(p.sku);
          return <article key={p.sku} data-sku={p.sku} className={picked?'pick':''}>
            <button className="shelf-image" disabled={blocked} aria-label={'查看'+p.title} onClick={()=>onDetails(p,p)}><img src={p.image} alt={p.title+' · '+p.color}/>{card.anchor_item&&<span className="paired-thumb"><img src={card.anchor_item.image} alt={card.anchor_item.title}/><small>{card.relation==='alternative'?'原款':card.anchor_item.category||'已选'}</small></span>}</button>
            <div className="shelf-text"><small>{p.category} · {p.color}</small><strong>{p.title}</strong><b>¥{p.cents/100}</b>
              {p.market&&<small className="shelf-market">示例月销 {p.market.sales_30d} · {p.market.seasons.join('')}</small>}
              {Object.entries(p.capability_evidence||{}).map(([label,fact])=><details key={label} className="capability-proof"><summary>{label} · 参数依据</summary><p>{fact}</p></details>)}
              {!!p.matches?.length&&<small className="taste-match">{p.matches.join(' / ')}</small>}
              {(p.pairing||picked)&&<p className="pick-reason">{p.pairing||p.reason}</p>}
            </div>
            {picking?<button className="shelf-action" disabled={blocked} aria-pressed={checked} onClick={()=>onCompare(p.sku)}>{checked?<Check size={13}/>:<Plus size={13}/>} {checked?'已选':'加入比较'}</button>:
              <button className="shelf-action" disabled={blocked} onClick={()=>onAsk(p.title+' · '+p.color)}><MessageCircle size={13}/> 问这款</button>}
            {!picking&&!card.anchor&&Object.entries(p.relation_actions||(p.can_style?{complement:'搭下装'}:{})).map(([relation,label])=><button key={relation} className="shelf-action" disabled={blocked} onClick={()=>update({anchor:p.sku,relation})}>{label}<ArrowRight size={12}/></button>)}
            {picked&&!picking&&<button className="pass-item" disabled={blocked} onClick={()=>update({excluded:[...card.excluded,p.sku]})}>暂不考虑</button>}
          </article>})}
      </div>
      <div className="discovery-tools">
        {!recommended.length&&!comparing&&<button disabled={blocked} onClick={()=>update({suggest:true})}>按现有条件推荐<ArrowRight size={13}/></button>}
        {(count>1||picking)&&<button disabled={blocked} onClick={()=>{if(compared.length)update({compared:[]});setChoosing(!picking);}}><GitCompareArrows size={14}/>{picking?'退出比较':'挑两款比较'}</button>}
        {Object.keys(card.feature_counts||{}).length>0&&<details className="feature-menu"><summary>必需功能<ChevronDown size={12}/></summary><div>{Object.entries(card.feature_counts).map(([label,n])=><button disabled={blocked} key={label} onClick={()=>update({requirements:[...(card.requirements||[]),label]})}>{label} · {n} 款</button>)}</div></details>}
        {Object.keys(facets).some(k=>k!==focus)&&<details><summary>其他筛选<ChevronDown size={12}/></summary><div>{Object.keys(facets).filter(k=>k!==focus).map(k=><button key={k} disabled={blocked} onClick={e=>{e.currentTarget.closest('details').open=false;setOther(k);}}>{labels[k]}</button>)}</div></details>}
      </div>
      {picking&&!comparing&&<p className="compare-hint">{compared.length?'已选「'+card.products[0].title+'」，再选一款即可比较。':'点两张商品卡上的“加入比较”。'}</p>}
    </>}
    {children}
  </div>
}
