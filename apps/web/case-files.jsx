import React,{useEffect,useState} from 'react';
export function CaseFiles({api,item,merchant=false,line=null}){
 const id=['complaint','refund'].includes(item?.kind)&&item.id;
 const path='/v1/'+(merchant?'merchant':'buyer')+'/complaints/'+id+'/photos';
 const listPath=path+(line?"?line="+encodeURIComponent(line):"");
 const [files,set]=useState([]),[err,error]=useState(''),[busy,lock]=useState(false);
 useEffect(()=>{let alive=true;set([]);if(id)api(listPath).then(v=>{if(alive)set(v);}).catch(e=>{if(alive)error(e.message);});return()=>{alive=false;};},[listPath,item?.version]);
 if(!id)return null;
 async function upload(e){const file=e.target.files?.[0];if(!file)return;e.target.value='';lock(true);error('');
 try{if(file.size>2097152)throw Error('图片请小于 2 MB。');const data=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(',')[1]);r.onerror=reject;r.readAsDataURL(file);});await api(path,{name:file.name,data,line});set(await api(listPath));}catch(ex){error(ex.message);}finally{lock(false);}}
 return <details className="case-files"><summary>本事项的凭据（{files.length}）</summary>{files.map(f=><div key={f.digest}>
   <a href={path+'/'+f.digest}>{f.label}</a> · {new Date(f.submitted_at).toLocaleDateString('zh-CN')}
   <details><summary>预览凭据</summary><img loading="lazy" alt={f.label} src={path+'/'+f.digest} style={{maxWidth:'100%',maxHeight:'60vh',objectFit:'contain'}}/></details>
 </div>)}
 {!merchant&&item.phase!=='resolved'&&<label>补充照片 <input aria-label="补充投诉照片" type="file" accept="image/png,image/jpeg" disabled={busy} onChange={upload}/></label>}{err&&<p role="alert">{err}</p>}</details>;
}
