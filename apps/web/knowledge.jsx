import React, {useEffect, useState} from 'react';

const endpoint = '/v1/merchant/knowledge';
const shops = {apparel: '青岚服饰', electronics: '数码配件店'};
const topics = {size:'尺码规格', wash:'洗护说明', compatibility:'设备兼容', activity:'活动条款', return:'售后政策', faq:'常见问题'};
const statuses = {draft:'草稿', released:'已发布', archived:'历史版本', revoked:'已撤销'};
const short = id => id ? String(id).slice(0, 8) : '无';
const formatDate = value => value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false}) : '长期有效';
const position = locator => typeof locator === 'string' ? locator :
  [locator?.sheet, locator?.cell_range, locator?.section_path?.join(' / '), locator?.paragraph_range?.join('–')].filter(Boolean).join(' · ');

export function Evidence({row, cid, api}) {
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  if (!row.segment_id) return row.source && <div>依据 · {row.source}</div>;
  async function read() {
    if (detail) { setDetail(null); return; }
    setLoading(true); setError('');
    try { setDetail(await api('/v1/conversations/' + cid + '/sources/' + encodeURIComponent(row.segment_id))); }
    catch (e) { setError(e.message); } finally { setLoading(false); }
  }
  return <div className="source-entry">
    <button type="button" disabled={loading} aria-expanded={!!detail} onClick={read}>
      {loading ? '正在核对来源…' : (detail ? '收起原文' : '查看原文')} · {row.title || row.source} · {position(row.locator)}{row.revoked && ' · 已撤销'}
    </button>
    {error && <p role="alert">{error}</p>}
    {detail && <div className="source-detail">
      <small>{detail.filename} · 修订 {short(detail.revision)} · {position(detail.locator)}</small>
      {detail.revoked && <strong>本修订已撤销，历史回复引用于撤销前。</strong>}
      <p>{detail.text}</p>
      {detail.parents?.map((p,i) => <p key={i}><small>{position(p.locator)}</small>{p.text}</p>)}
      <small>有效期 · {formatDate(detail.valid_from)} 至 {formatDate(detail.valid_until)}</small>
    </div>}
  </div>;
}

async function pack(file) {
  return new Promise((resolve,reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.onerror = () => reject(Error('读取文件失败。'));
    reader.readAsDataURL(file);
  });
}
const emptyMeta = {sku:'', activity:'', event:'', region:'', fact_key:'', value:''};
const metaLabels = {sku:'商品 SKU', activity:'活动标识', event:'适用事件', region:'地区', fact_key:'事实标识', value:'结论值'};
const iso = value => value ? value + ':00+08:00' : null;

function ImportForm({api, busy, run, show}) {
  const [kind, setKind] = useState('faq');
  const [key, setKey] = useState('');
  const [title, setTitle] = useState('');
  const [begin, setBegin] = useState('2026-11-30T00:00');
  const [end, setEnd] = useState('');
  const [file, setFile] = useState(null);
  const [meta,setMeta] = useState(emptyMeta);
  const [fileVersion,setFileVersion] = useState(0);
  function example() {
    const text = '# 包装说明\n\n## 礼品包装\n本店礼盒可回收，请保留外盒上的商品标签。';
    setKind('faq'); setKey('gift-packaging'); setTitle('礼品包装说明');
    setMeta({...emptyMeta, fact_key:'gift-packaging', value:'保留外盒上的商品标签'});
    setFile(new File([text], '礼品包装说明.md', {type:'text/markdown'})); setFileVersion(v=>v+1);
  }
  async function submit(e) {
    e.preventDefault();
    await run(async () => {
      if (!file || file.size > 4*1024*1024) throw Error('请选择不超过 4 MiB 的资料。');
      const preview = await api(endpoint + '/imports', {
        kind, document_key:key.trim(), title:title.trim(), filename:file.name, content_base64:await pack(file),
        valid_from:iso(begin), valid_until:iso(end), metadata:Object.fromEntries(Object.entries(meta).filter(([,v])=>v.trim()))
      });
      await show(preview);
    });
  }
  return <form className="kb-form" onSubmit={submit}>
    <h2>导入资料</h2><p>支持 CSV、XLSX 和 Markdown。相同资料标识用于追踪修订。</p>
    <label>文件<input key={fileVersion} type="file" accept=".md,.csv,.xlsx" onChange={e=>setFile(e.target.files[0] || null)}/></label>
    <div className="kb-inline"><button type="button" onClick={example}>载入示例资料</button><small>{file?.name}</small></div>
    <label>标题<input required maxLength={200} value={title} onChange={e=>setTitle(e.target.value)}/></label>
    <div className="kb-grid"><label>资料类型<select value={kind} onChange={e=>setKind(e.target.value)}>
      {Object.entries(topics).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>资料标识<input required maxLength={100} value={key} onChange={e=>setKey(e.target.value)} placeholder="gift-packaging"/></label></div>
    <div className="kb-grid"><label>生效时间（北京时间）<input required type="datetime-local" value={begin} onChange={e=>setBegin(e.target.value)}/></label>
      <label>截止时间（可选）<input type="datetime-local" value={end} onChange={e=>setEnd(e.target.value)}/></label></div>
    <details open={['activity','return'].includes(kind)}><summary>适用范围与条件</summary><div className="kb-grid">
      {Object.keys(emptyMeta).map(k=><label key={k}>{metaLabels[k]}{k==='event' ?
        <select value={meta[k]} onChange={e=>setMeta({...meta,[k]:e.target.value})}>
          <option value="">随资料类型</option><option value="ordered">下单</option><option value="delivered">签收</option><option value="applied">申请</option></select>
        : <input value={meta[k]} onChange={e=>setMeta({...meta,[k]:e.target.value})}/>}</label>)}
    </div></details>
    <button type="submit" className="kb-primary" disabled={busy || !file}>导入并查看预览</button>
  </form>;
}

export function KnowledgeDesk({api: request}) {
  const [shop,setShop] = useState(new URL(location.href).searchParams.get('shop')==='electronics'?'electronics':'apparel');
  const [data,setData] = useState(null);
  const [preview,setPreview] = useState(null);
  const [older,setOlder] = useState(null);
  const [reason,setReason] = useState('');
  const [target,setTarget] = useState('');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const [notice,setNotice] = useState('');
  const api = (url, body) => request(url, body, {'X-Knowledge-Shop':shop});
  useEffect(()=>{ let active=true;
    const selected=new URLSearchParams(location.search).get('shop');
    request(endpoint).then(d=>{if(active && (!selected || selected===d.merchant)){setShop(d.merchant);setData(d);}}).catch(e=>{if(active&&e.status!==401)setError(e.message);});
    return ()=>{active=false;};
  },[]);
  async function run(fn) {
    setBusy(true); setError(''); setNotice('');
    try { await fn(); } catch(e) { setError(e.message); } finally {setBusy(false);}
  }
  async function refresh() {
    const d=await api(endpoint);
    if(d.merchant!==shop) {setData(null); throw Error('运营身份已切换，请重新进入所选店铺。');}
    setData(d); return d;
  }
  async function show(next, inventory) {
    setPreview(next); setOlder(null); setReason('');
    if(!inventory) await refresh();
    if(next.previous_revision) setOlder(await api(endpoint+'/imports/'+next.previous_revision));
  }
  const login = () => run(async()=>{
     await refresh();
    setPreview(null);setOlder(null);setTarget('');
  });
  const current = data?.documents.find(i=>i.revision===preview?.revision);
  const status = current?.status;
  const previousText = new Map((older?.segments || []).map(s=>[position(s.locator),s.text]));
  return <main className="knowledge-main"><header className="kb-header"><div><small>商户运营</small><h1>商品与政策资料库</h1></div><a href={'/?view=releases&shop='+shop}>接待配置与发布 →</a></header>
    <div className="kb-toolbar"><span>{shops[shop]}</span>
    <button disabled={busy} onClick={login}>{data?'刷新本店资料':'进入本店资料库'}</button>
    {data && <small>当前发布 · {short(data.release_id)}</small>}</div>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    {!data && <div className="operator-empty"><span className="empty-symbol">▤</span><h2>查看客服答复的原始依据</h2><p>选择店铺并进入资料库，可以逐行核对商品尺码、兼容表和政策条款，也可以导入新版资料。</p></div>}
    {data && <div className="kb-columns"><div>
      <section><h2>本店资料</h2><div className="kb-list">{data.documents.map(d=><button key={d.revision} disabled={busy}
        aria-current={preview?.revision===d.revision?'true':undefined} onClick={()=>run(async()=>show(await api(endpoint+'/imports/'+d.revision),data))}>
        <strong>{d.title}</strong><span>{statuses[d.status] || d.status} · {topics[d.kind]} · {short(d.revision)}</span></button>)}</div></section>
      <ImportForm api={api} run={run} busy={busy} show={show}/>
    </div><div className="kb-review"><section><h2>修订预览</h2>{!preview?<p>选择资料查看解析结果，或导入新修订。</p>:<>
      <h3>{preview.title}</h3><small><a href={endpoint+'/imports/'+preview.revision+'/original'}>下载原件 · {preview.filename}</a> · {statuses[status] || status} · {short(preview.revision)}</small>
      <p>有效期 · {formatDate(preview.valid_from)} 至 {formatDate(preview.valid_until)}</p>
      {preview.issues?.length>0 && <p role="alert">{preview.issues.join('；')}</p>}
      {older && <p>对照已发布修订 {short(older.revision)}</p>}
      {preview.segments.map((s,i)=><div className="kb-segment" key={i}><small>{position(s.locator)}{s.sku && ' · '+s.sku}</small>
        {older && previousText.get(position(s.locator))!==s.text && <small>{previousText.has(position(s.locator))?'修订前 · '+previousText.get(position(s.locator)):'新增原段'}</small>}
        <p>{s.text}</p>{s.parents?.map((p,j)=><small key={j}>{p.text}</small>)}</div>)}
      {older?.segments?.filter(s=>!preview.segments.some(n=>position(n.locator)===position(s.locator))).map((s,i)=>
        <div className="kb-segment" key={i}><small>本修订移除 · {position(s.locator)}</small><p>{s.text}</p></div>)}
      {status==='draft' && <button className="kb-primary" disabled={busy || !!preview.issues.length} onClick={()=>run(async()=>{
        await api(endpoint+'/releases',{revisions:[preview.revision],expected_parent:data.release_id});
        await refresh();setNotice('本店已发布该修订。');
      })}>批准发布此修订</button>}
      {['released','archived'].includes(status) && <div><label>撤销原因<input value={reason} onChange={e=>setReason(e.target.value)} maxLength={500}/></label>
        <button disabled={busy || !reason.trim()} onClick={()=>run(async()=>{
          await api(endpoint+'/imports/'+preview.revision+'/revoke',{reason});await refresh();setNotice('已撤销此修订。');
        })}>撤销此修订</button></div>}
    </>}</section>
      <section><h2>发布记录</h2><label>回滚目标<select value={target} disabled={busy} onChange={e=>setTarget(e.target.value)}>
        <option value="">选择历史发布版本</option>{data.releases.filter(r=>r.release_id!==data.release_id).map(r=>
          <option key={r.release_id} value={r.release_id}>{formatDate(r.created_at)} · {short(r.release_id)}</option>)}</select></label>
        <button disabled={busy || !target} onClick={()=>run(async()=>{
          await api(endpoint+'/releases/'+target+'/rollback',{expected_parent:data.release_id});await refresh();setPreview(null);setOlder(null);setTarget('');setNotice('已按所选历史版本完成回滚。');
        })}>回滚本店发布</button></section>
    </div></div>}
  </main>;
}

