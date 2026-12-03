import {BodyRangeTable} from './body-fit';
import React,{useEffect,useRef,useState} from 'react';
import {ArrowLeft,ArrowRight,Check,ChevronRight,Compass,X} from 'lucide-react';
import './collection.css';
import {FinderInputs} from './finder-controls';

const money=c=>'¥'+(c/100).toLocaleString('zh-CN');
const optionImage=(p,opt)=>p.option_images?.[opt]||p.image;

export function Modal({title,close,children}){
 const ref=useRef(null);
 useEffect(()=>{
   const dialog=ref.current;
   const opener=document.activeElement;
   const previous=document.body.style.overflow;
   dialog.showModal();
   document.body.style.overflow='hidden';
   return ()=>{
     dialog.close();
     document.body.style.overflow=previous;
     if(opener instanceof HTMLElement && opener.isConnected)opener.focus({preventScroll:true});
   };
 },[]);
 return <dialog className="collection-dialog" ref={ref} aria-label={title} onCancel={close} onClick={e=>{if(e.target===ref.current){const r=ref.current.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close();}}}>
 <div className="collection-dialog-head"><strong>{title}</strong><button className="circle-btn" aria-label="关闭商品窗口" onClick={close}><X size={19}/></button></div>{children}</dialog>;
}

function SizeTable({chart,option,choose}){
 return <div className="size-scroll"><table className="size-chart"><caption>成衣尺寸 · 单位 cm</caption><thead><tr><th>尺码</th>{chart.labels.map(k=><th key={k}>{k}</th>)}</tr></thead><tbody>
 {Object.entries(chart.rows).map(([size,values])=><tr key={size} data-active={size===option}><th><button aria-label={'查看 '+size+' 码'} aria-pressed={size===option} onClick={()=>choose(size)}>{size}</button></th>{values.map((v,i)=><td key={i}>{v}</td>)}</tr>)}</tbody></table></div>;
}

function DeviceCheck({check,answers,setAnswers}){
 const [first,second]=answers;
 const result=first!==null&&second!==null?check.results[first*2+second]:null;
 return <div className="device-check">{check.questions.map((q,i)=>(i===0||first!==null)&&<fieldset className="variant-chips" key={q}><legend>{q}</legend>{check.choices[i].map((label,index)=><button key={label} aria-pressed={answers[i]===index} onClick={()=>setAnswers(i===0?[index,null]:[first,index])}>{label}</button>)}</fieldset>)}{result&&<div className="device-result"><Check size={16}/><span>{result}</span></div>}</div>;
}

export function Detail({id,p,brief,back,buy,busy,initialOption,api,cid,onStyle}){
 const [option,setOption]=useState(initialOption||p.default_option),[measure,setMeasure]=useState(''),[tab,setTab]=useState('参数');
 const [answers,setAnswers]=useState([null,null]);
 const [guide,setGuide]=useState(null),guidanceVersion=useRef(0);
 async function explainChoice(selected,device){
   if(!api)return;
   const version=++guidanceVersion.current;
   setGuide({loading:true});
   try{
     const note=await api('/v1/store/spec-note',{sku:id,option:selected,cid,device_choices:device});
     if(version===guidanceVersion.current)setGuide(note);
   }catch{
     if(version===guidanceVersion.current)setGuide({text:'导购说明暂时无法载入，可继续核对下方商品资料。'});
   }
 }
 function choose(value){
   if(option===value)return;
   setOption(value);explainChoice(value,answers);
 }
 function chooseDevice(values){
   if(values.every((value,i)=>value===answers[i]))return;
   setAnswers(values);explainChoice(option,values);
 }
 const table=p.measurements;
 const chart=Array.isArray(table?.labels) && table.labels.includes(table.reference) &&
   p.options.length && p.options.every(size=>Array.isArray(table.rows?.[size]) &&
     table.rows[size].length===table.labels.length && table.rows[size].every(Number.isFinite)) ? table : null;
 const reference=chart?.reference;
 const matrix=p.compatibility;
 const deviceCheck=matrix?.questions?.length===2 && matrix.choices?.length===2 &&
   matrix.choices.every(pair=>Array.isArray(pair)&&pair.length===2) && matrix.results?.length===4 ? matrix : null;
 const helper=chart?'尺码助手':deviceCheck?'适配核对':null;
 const column=chart?.labels.indexOf(reference);
 const value=measure.trim()?Number(measure):null;
 const validInput=Number.isFinite(value)&&value>0&&value<=250;
 const dims=chart?Object.entries(chart.rows).map(([size,vs])=>[size,vs[column]]):[];
 const inRange=validInput&&dims.length>0&&value>=dims[0][1]-2&&value<=dims.at(-1)[1]+2;
 const nearest=inRange?dims.reduce((a,b)=>Math.abs(b[1]-value)<Math.abs(a[1]-value)?b:a):null;
 const stock=p.stock?.[option]||0;
 const specs=Object.entries(p.specs||{});
 return <div className="product-detail"><div className="detail-visual"><img src={optionImage(p,option)} alt={p.title+' · '+(p.option_colors?.[option]||p.color)}/><span>{p.category} / {p.option_colors?.[option]||p.color}</span></div>
 <div className="detail-content">{back&&<button className="text-action" onClick={back}><ArrowLeft size={14}/>返回对比</button>}
 <div className="detail-taxonomy">{(p.tags||[]).join('　/　')}</div><h2 tabIndex={-1}>{p.title}</h2><strong className="detail-price">{money(p.cents)}</strong>
 <p className="detail-intro">{p.description}</p>
 {p.reference&&<small>型号 {p.reference.model} · <a href={p.reference.url} target="_blank" rel="noreferrer">{p.reference.publisher} 商品资料与原图 ↗</a></small>}
 {p.market&&<section className="market-facts" aria-label="销量、季节与买家评价">
   <div><strong>近 30 天售出 {p.market.sales_30d} 件</strong><small>店铺演示数据</small></div>
   <p>{p.market.seasons.join(' / ')} · {p.market.season_note}</p>
   <details><summary>查看 {p.market.reviews.length} 条示例买家评价</summary>{p.market.reviews.map(r=><blockquote key={r.text}><small>{r.rating} / 5</small>{r.text}</blockquote>)}</details>
 </section>}
 {onStyle&&<div className="relation-actions">{Object.entries(p.relation_actions||{}).map(([intent,label])=><button key={intent} className="style-look" disabled={busy} onClick={()=>onStyle(id,intent)}>{label==='搭下装'?'用这件上装搭下装':label} <ArrowRight size={15}/></button>)}</div>}
 <div className="detail-tabs">{['参数',helper].filter(Boolean).map(x=><button key={x} aria-pressed={x===tab} onClick={()=>setTab(x)}>{x==='参数'?'商品详情':x}</button>)}</div>
 {(tab==='参数'||!helper)?<dl className="spec-list">{specs.map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{v}</dd></React.Fragment>)}</dl>:deviceCheck?<DeviceCheck check={deviceCheck} answers={answers} setAnswers={chooseDevice}/>:<div className="size-helper">
   {Object.keys(p.fit||{}).length>0?<details className="body-fit-source"><summary>按身高、体重查尺码</summary><BodyRangeTable ranges={p.fit}/></details>:<p>本款按合身衣物的{reference}核对尺码。</p>}
   <div className="fit-control">
     <label>用合身衣物的{reference}选码
       <span><input type="number" step="0.5" inputMode="decimal" value={measure}
         onChange={e=>setMeasure(e.target.value)} placeholder="输入成衣围度（cm）"/><b>cm</b></span>
     </label>
     <div className="fit-scale">
       <input type="range" aria-label={'调整参考衣物'+reference} min={dims[0][1]} max={dims.at(-1)[1]}
         step="0.5" value={inRange?value:chart.rows[option][column]} onChange={e=>setMeasure(e.target.value)}/>
       <div aria-hidden="true">{dims.map(([size,v])=><span key={size}>{size}<small>{v}</small></span>)}</div>
     </div>
     <small>{chart.method} 手工测量约有 1–2 cm 误差。</small>
     {measure!==''&&(nearest?<div className="fit-result" role="status"><span>最接近 <b>{nearest[0]}</b> 码 · {reference} {nearest[1]} cm</span><button disabled={option===nearest[0]} onClick={()=>choose(nearest[0])}>{option===nearest[0]?'已选此码':'采用此码'}</button></div>:<p role="status">请核对成衣围度，当前尺码表无法给出可靠匹配。</p>)}
   </div>
   <SizeTable chart={chart} option={option} choose={choose}/>
 </div>}

 {!helper&&<p>{p.shop==='apparel'?'本款完整尺码表待补充。':'本款适配核对表待补充。'}</p>}
 <fieldset className="variant-chips"><legend>{p.shop==='apparel'?'选择尺码':'选择款式'}</legend>{p.options.map(o=><button key={o} aria-pressed={option===o} onClick={()=>choose(o)}>{p.option_colors?.[o]||o}</button>)}</fieldset>
 {chart&&<p className="current-fit" aria-live="polite">{option} 码 · {chart.labels[0]} {chart.rows[option][0]} cm · {reference} {chart.rows[option][column]} cm</p>}
 {guide&&<p className="spec-note" role="status" data-request={guide.model_request_id}><b>{guide.loading?'客服正在核对…':guide.author==='finder_llm'?'AI 导购':'商品资料'}</b> {guide.text}</p>}
 <div className="detail-foot"><span><strong>{p.option_colors?.[option]||option}</strong> · {stock?'现货 '+stock+' 件':'该规格暂时售罄'}</span><button className="collection-cta" disabled={busy||!stock} onClick={()=>buy(id,option,{...brief,reference_cm:nearest?value:null,device_choices:answers.every(v=>v!==null)?answers:null})} aria-busy={busy||undefined}>{busy?'正在打开订单…':'带此规格去咨询或下单'} <ArrowRight size={16}/></button></div></div></div>;
}

function Finder({shop,close,start,busy}){
 const [purpose,setPurpose]=useState('随便看看');
 const [error,setError]=useState('');
 const requestKey=useRef(crypto.randomUUID());
 async function enter(){
   setError('');
   try{await start(purpose,requestKey.current);}
   catch(e){setError(e.message);}
 }
 return <Modal close={close} title="选购向导"><div className="finder-body">
   <FinderInputs {...{shop,purpose,setPurpose}}/>
   {error&&<p role="alert">{error}</p>}
   <div className="finder-foot"><button className="collection-cta" disabled={busy} onClick={enter}>
     {busy?'正在打开对话…':'和客服一起挑选'}<ArrowRight size={16}/></button></div>
 </div></Modal>;
}

export function Collection({products,shop,buy,busy,startFinder,api}){
 const [category,setCategory]=useState('全部'),[item,setItem]=useState(()=>new URLSearchParams(location.search).get('item'));
 const [guided,setGuided]=useState(false);
 const [query,setQuery]=useState('');
 useEffect(()=>{if(location.hash==='#collection')document.getElementById('collection')?.scrollIntoView();},[]);
 const entries=Object.entries(products),categories=['全部',...new Set(entries.map(([,p])=>p.category))];
 function closeItem(){setItem(null);const u=new URL(location.href);u.searchParams.delete('item');history.replaceState(null,'',u);}
 const terms=query.trim().toLowerCase().split(/\s+/).filter(Boolean);
 const displayed=entries.filter(([sku,p])=>{
   const words=[sku,p.title,p.category,p.description,p.reference?.publisher,...p.tags].join(' ').toLowerCase();
   return (category==='全部'||p.category===category)&&terms.every(term=>words.includes(term)||words.replace(/\s+/g,'').includes(term));
 });
 return <section id="collection" className="shop-collection" aria-label="店内商品"><div className="collection-banner" data-shop={shop}>
 <div><span className="collection-kicker">{shop==='apparel'?'青岚服饰':'数码配件店'}　/　选品目录</span><h2>{shop==='apparel'?'日常衣橱':'随行数码'}</h2><p>{shop==='apparel'?'从纱线、剪裁，到合身的那一码。':'比较接口、重量与功率，选对随身装备。'}</p><button onClick={()=>setGuided(true)}><Compass size={16}/>选购向导<ArrowRight size={15}/></button></div></div>
 {shop==='electronics'&&<label className="catalog-search">搜索本店<input type="search" value={query} placeholder="商品名称、型号或参数" onChange={e=>setQuery(e.target.value)}/></label>}
 <div className="collection-bar"><div aria-label="商品类别">{categories.map(c=><button key={c} aria-pressed={c===category} onClick={()=>setCategory(c)}>{c}</button>)}</div><small>{displayed.length} 款商品</small></div>
 {displayed.length===0&&<p role="status">当前条件下没有商品，可更换关键词或类别。</p>}
 <div className="photo-grid">{displayed.map(([id,p])=><button className="photo-card" key={id} onClick={()=>setItem(id)} aria-label={'查看'+p.title}><div className="photo-frame"><img src={p.image} alt={p.title} loading="lazy"/><span><ChevronRight size={16}/></span></div><div className="photo-info"><small>{p.category} · {p.color}</small><div><h3>{p.title}</h3><b>{money(p.cents)}</b></div><span>{p.measurements?p.options[0]+' – '+p.options.at(-1):p.specs?.['主要规格']}</span></div></button>)}</div>
 {item&&products[item]&&<Modal title="商品详情" close={closeItem}><Detail api={api} onStyle={(sku,intent)=>startFinder('随便看看',crypto.randomUUID(),sku,intent)} key={item} id={item} p={products[item]} buy={buy} busy={busy} brief={{purpose:'直接选购',budget_yuan:null,compared:[]}}/></Modal>}
 {guided&&<Finder shop={shop} close={()=>setGuided(false)} start={startFinder} busy={busy}/>}</section>;
}

