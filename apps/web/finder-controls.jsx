import React,{useEffect,useRef} from 'react';
import {ArrowRight, BriefcaseBusiness, Check, Coffee, Layers, Monitor, Mountain, PlugZap} from 'lucide-react';

const scenes={
  apparel:[
    ['随便看看',Layers,'浏览所有在售款'],
    ['通勤',BriefcaseBusiness,'上班穿着，方便搭配'],
    ['周末',Coffee,'休闲出门，活动自在'],
    ['叠穿',Layers,'在内搭与外套之间加一层'],
    ['出游',Mountain,'轻便出行，考虑打理方式'],
  ],
  electronics:[
    ['随便看看',Layers,'从全店商品开始'],
    ['通勤',BriefcaseBusiness,'随身携带，关注重量'],
    ['出游',Mountain,'旅途补电，兼顾续航'],
    ['双设备',PlugZap,'同时连接或给两台设备补电'],
    ['桌面',Monitor,'整理接口，连接桌面外设'],
  ],
};

export function FinderInputs({shop,purpose,setPurpose}){
  return <div className="finder-workspace">
    <figure className="finder-cover"><img src={'/catalog/'+shop+'-story.webp'} alt={shop==='apparel'?'服饰系列':'数码配件系列'}/>
      <figcaption><span>{shop==='apparel'?'日常衣橱':'随行数码'}</span><strong>{purpose==='随便看看'?'先逛逛':purpose}</strong></figcaption>
    </figure>
    <div className="finder-inputs">
      <h2 id="finder-question" tabIndex={-1}>这次主要在什么场景用？</h2>
      <div className="scene-options">
        {scenes[shop].map(([name,Icon,detail])=><button type="button" key={name} aria-label={name}
          aria-pressed={name===purpose} onClick={()=>setPurpose(name)}>
          <span className="scene-icon"><Icon size={19}/></span><span><strong>{name}</strong><small>{detail}</small></span>
          <i aria-hidden="true">{name===purpose&&<Check size={12}/>}</i>
        </button>)}
      </div>
    </div>
  </div>;
}

export function ReplaceCandidate({products,id,pair,onReplace,onCancel}){
  const heading=useRef(null);
  useEffect(()=>{if(id)heading.current?.focus();},[id]);
  if(!id)return null;
  return <section className="replace-candidate" aria-label="替换对比商品">
    <div><strong ref={heading} tabIndex={-1}>把{products[id].title}加入对比</strong><button type="button" onClick={onCancel}>取消</button></div>
    <p>选择要换下的商品</p>
    {pair.map(k=><button type="button" key={k} onClick={()=>onReplace(k)}>
      <img src={products[k].image} alt=""/><span>{products[k].title}</span><ArrowRight size={15}/></button>)}
  </section>;
}
