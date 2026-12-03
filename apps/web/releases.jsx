import React, {useEffect, useState} from 'react';
import {BuyerSurface} from './surfaces';
import {RsiDesk} from './rsi';

function BuyerPreview({draft}) {
  const [example,setExample] = useState(0);
  const [step,setStep] = useState(0);
  const [parent,setParent] = useState(false);
  const examples = parent ? draft.parent_examples : draft.examples;
  const screens = examples[example].screens;
  const row = screens[step];
  function next() { setStep(n=>Math.min(n+1,screens.length-1)); }
  return <section className="service-preview"><h3>买家视图预演</h3><small>示例资料 · 操作仅推进本页预演</small>
    <label>预演版本<select value={parent?'parent':'draft'} onChange={e=>{setParent(e.target.value==='parent');setStep(0);}}>
      <option value="draft">候选版</option><option value="parent">当前版</option></select></label>
    <label>预演场景<select value={example} onChange={e=>{setExample(Number(e.target.value));setStep(0);}}>
      {examples.map((item,i)=><option key={item.label} value={i}>{item.label}</option>)}</select></label>
    {row && <BuyerSurface row={row} preview send={next} fallback={<p>{row.text}</p>}/>}
    {step>0 && <button onClick={()=>setStep(step-1)}>上一步</button>}
    {step+1<screens.length && <button onClick={next}>下一步</button>}
  </section>;
}

const base = '/v1/merchant/releases';
const shops = {apparel: '青岚服饰', electronics: '数码配件店'};
const format = value => typeof value === 'object' && value !== null ? JSON.stringify(value, null, 2) : value ?? '无';

export function ReleaseDesk({api}) {
  const [shop, setShop] = useState(new URLSearchParams(location.search).get('shop') === 'electronics' ? 'electronics' : 'apparel');
  const [data, setData] = useState(null);
  const initial = new URLSearchParams(location.search);
  const [tab,setTab] = useState(initial.get('tab') || (initial.has('source_case') || initial.has('evaluation') ? 'lab' : 'config'));
  function switchTab(id) {
    const url = new URL(location.href);
    url.searchParams.set('tab',id);
    history.replaceState(null,'',url);
    setTab(id);
  }
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [title, setTitle] = useState('');
  const [sleeve, setSleeve] = useState('');
  const [revision, setRevision] = useState('');
  const [config, setConfig] = useState(null);
  const [flow, setFlow] = useState('');
  const [draft, setDraft] = useState(null);
  const [settings, setSettings] = useState(null);
  const request = (path, body) => api(path, body, {'X-Knowledge-Shop':shop});

  function loadPage(page) {
    setData(page); setSettings(page.settings); setConfig(page.current.config); setDraft(null);
    setFlow(JSON.stringify(page.current.config.flow, null, 2));
    setTitle(''); setSleeve(''); setRevision('');
  }
  useEffect(() => {
    let live = true;
    setBusy(true); setData(null); setMessage(''); setError('');
    (async () => {
      
      const page = await request(base);
      if (live) loadPage(page);
    })().catch(e => {if(live) setError(e.message);}).finally(() => {if(live) setBusy(false);});
    return () => { live = false; };
  }, [shop]);

  async function run(fn) {
    setBusy(true); setError(''); setMessage('');
    try { await fn(); } catch(e) { setError(e.message); } finally { setBusy(false); }
  }
  function example() {
    setDraft(null); setRevision('');
    if (shop === 'apparel') {
      setTitle('常规 M 码复测'); setSleeve('61');
      setConfig({...config, reply_template:'本店复测记录：{answer}'});
    } else {
      setTitle('兼容咨询 · 线材提示');
      setConfig({...config, reply_template:'{answer}\n如需核对其他线材，请告诉我两端的接口。'});
    }
  }
  const preview = () => run(async () => {
    let parsed;
    try { parsed = JSON.parse(flow); } catch { throw Error('请检查流程 JSON 的括号和引号。'); }
    const saved = await request(base, {title, expected_parent:data.current.release_id,
      config:{...config,flow:parsed}, revisions:revision ? [revision] : [], sleeve_cm:sleeve ? Number(sleeve) : null});
    setDraft(saved); setData(await request(base)); setMessage('已保存草稿，可核对下方差异与示例路径。');
  });
  async function switched(result) {
    loadPage(await request(base)); setMessage('V' + result.edition + ' 已生效，新事项将使用「' + result.title + '」。');
  }
  const change = fn => event => {setDraft(null); fn(event.target.value);};
  return <main className="knowledge-main"><header className="kb-header"><div><small>商户运营</small><h1>接待配置与发布</h1></div>
    <div>{initial.get('order')&&<a href={'/?view=operations&shop='+shop+'&order='+encodeURIComponent(initial.get('order'))}>回到来源订单　</a>}<a href={'/?view=knowledge&shop='+shop}>管理店铺资料 →</a></div></header>
    <div className="kb-toolbar"><span>{shops[shop]}</span>
      {data && <strong>当前 V{data.current.edition} · {data.current.title}</strong>}</div>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    <div className="operator-tabs">{[['config','接待配置'],['lab','改进实验']].map(([id,name])=><button aria-pressed={tab===id} key={id} onClick={()=>switchTab(id)}>{name}</button>)}</div>
    {data && tab==='lab' && <RsiDesk key={shop} request={request} data={data} refresh={async()=>loadPage(await request(base))}/>}
    {data && tab==='config' && <div className="kb-columns"><div><section className="kb-form"><h2>编辑下一版</h2>
      <button disabled={busy} onClick={example}>{shop==='apparel'?'载入尺码复测示例':'载入线材提示示例'}</button>
      {shop==='apparel' && <button disabled={busy} onClick={()=>{
        let next;
        try { next=JSON.parse(flow); } catch {setError('请先修正流程 JSON。');return;}
        const rule=next.nodes.resolve?.routes?.rules.find(r=>r.when.length===1 && r.when[0].field==='target_sku' && r.when[0].op==='present');
        if(!rule || !next.nodes.choose || !next.nodes.lookup) {setError('请在流程 JSON 中编辑本店选款条件。');return;}
        rule.next=rule.next==='choose'?'lookup':'choose';
        setFlow(JSON.stringify(next,null,2));setDraft(null);setRevision('');setSleeve('');
        setTitle(rule.next==='choose'?'选款时先确认目标款':'已知款式直接查表');
      }}>切换已知款的确认步骤</button>}
      {shop==='apparel' && <button disabled={busy} onClick={()=>{
        let next;
        try {next=JSON.parse(flow);} catch {setError('请先修正流程 JSON。');return;}
        const routes=next.nodes?.resolve?.routes;
        if (!routes || next.nodes?.choose?.field!=='target_sku' || next.nodes?.lookup?.kind!=='read'){
          setError('请在本店流程的分支中配置 service_mode 条件。');return;
        }
        const rules=['guided','direct'].map((mode,i)=>({when:[{field:'target_sku',op:'present'},
          {field:'service_mode',op:'eq',value:mode}],next:i===0?'choose':'lookup'}));
        const rest=routes.rules.filter(rule=>!rules.some(p=>rule.when.length===p.when.length &&
          p.when.every(w=>rule.when.some(c=>c.field===w.field && c.op===w.op && c.value===w.value))));
        routes.rules=[...rules,...rest];setFlow(JSON.stringify(next,null,2));setDraft(null);
        setTitle(t=>t || '按买家偏好确认已知款');
      }}>采用买家办理偏好</button>}
      <label>店铺卡片布局<select value={config.presentation?.layout || 'table'}
        onChange={change(layout=>setConfig({...config,presentation:{...config.presentation,layout}}))}>
        <option value="table">表格对照</option><option value="list">逐项阅读</option></select></label>
      <label>结果卡阅读顺序<select value={config.presentation?.order || 'summary_first'}
        onChange={change(order=>setConfig({...config,presentation:{...config.presentation,order}}))}>
        <option value="summary_first">先看答复</option><option value="facts_first">先看明细和来源</option></select></label>
      <label>版本名称<input value={title} onChange={change(setTitle)} placeholder={shop==='apparel'?'常规 M 码复测':'兼容咨询答复调整'}/></label>
      {shop==='apparel' && <label>常规 M 码袖长（cm）<input type="number" min="1" max="200" value={sleeve}
        onChange={change(setSleeve)} placeholder="试填 61，预览原表行与新值"/></label>}
      <label>答复模板<textarea value={config.reply_template} rows={2} onChange={change(v=>setConfig({...config,reply_template:v}))}/></label>
      <small>{'保留 {answer} 插入检索答案，可在前后添加本店用语。'}</small>
      <label>采用资料库草稿<select value={revision} onChange={change(setRevision)}><option value="">沿用当前资料</option>
        {data.imports.map(r=><option key={r.revision} value={r.revision}>{r.title} · {r.revision.slice(0,8)}</option>)}</select></label>
      <label>商品问题转接队列<select value={config.queues.catalog_support}
        onChange={change(v=>setConfig({...config,queues:{...config.queues,catalog_support:v}}))}>
        {['服务','政策','售后','履约'].map(q=><option key={q}>{q}</option>)}</select></label>
      <details><summary>编辑流程和组件文字</summary><label>流程 JSON<textarea rows={12} value={flow} onChange={change(setFlow)}/></label>
        {Object.entries(config.catalog).map(([key,value])=><label key={key}>{key}<input value={value}
          onChange={change(v=>setConfig({...config,catalog:{...config.catalog,[key]:v}}))}/></label>)}</details>
      <button className="kb-primary" disabled={busy || !title.trim()} onClick={preview}>保存并预览草稿</button></section>
      <section><h2>已保存草稿</h2>{data.drafts.length ? data.drafts.map(d=><button key={d.id} disabled={busy}
        onClick={()=>run(async()=>setDraft(await request(base+'/drafts/'+d.id)))}>{d.title}</button>) : <p>暂无草稿。</p>}</section>
      <section><details><summary>管理员 · 接待时间与知识查询</summary>
        <label>开始接待<input type="time" value={settings.opens} onChange={e=>setSettings({...settings,opens:e.target.value})}/></label>
        <label>结束接待<input type="time" value={settings.closes} onChange={e=>setSettings({...settings,closes:e.target.value})}/></label>
        <label>知识查询<select value={String(settings.search_enabled)} onChange={e=>setSettings({...settings,search_enabled:e.target.value==='true'})}>
          <option value="true">开放</option><option value="false">暂停</option></select></label>
        <button disabled={busy} onClick={()=>run(async()=>{
          
          await request('/v1/merchant/service-settings',settings); setData(await request(base)); setMessage('本店接待设置已生效。');
        })}>保存店铺设置</button>
        {data.last_setting_change && <p>{data.last_setting_change.operator} · {new Date(data.last_setting_change.changed_at).toLocaleString('zh-CN')}</p>}
      </details></section>
    </div><div className="kb-review"><section><h2>发布预览</h2>{draft ? <><h3>{draft.title}</h3>
      {draft.changes.map((c,i)=><div className="kb-segment" key={i}><strong>{c.label}</strong>
        <small>当前</small><pre>{format(c.before)}</pre><small>候选</small><pre>{format(c.after)}</pre></div>)}
      {!draft.changes.length && <p>沿用父版的内容。</p>}
      <h3>流程试走</h3><small>以示例槽位与检索状态预演分支。</small>
      <BuyerPreview key={draft.id} draft={draft}/>
      {draft.examples.map((e,i)=><p key={e.label}><strong>{e.label}</strong><br/>
        {draft.parent_examples[i].steps.join(' → ')!==e.steps.join(' → ') && <small>当前 · {draft.parent_examples[i].steps.join(' → ')}<br/>候选 · </small>}
        {e.steps.join(' → ')}</p>)}
      <button className="kb-primary" disabled={busy || draft.parent_id!==data.current.release_id}
        onClick={()=>run(async()=>switched(await request(base+'/'+draft.id+'/publish',{})))}>发布此版</button>
      {draft.parent_id!==data.current.release_id && <p>当前版本已更新，请基于当前版重建草稿。</p>}</> : <p>保存草稿后可查看逐项变化及两版资料原文。</p>}</section>
      <section><h2>当前版绑定内容</h2><p>流程 {data.current.config.flow.flow} · 修订 {data.current.flow_revision}</p>
        <small>知识 {data.current.knowledge_release_id.slice(0,8)} · 组件目录 {data.current.catalog_version} · 提示 {data.current.prompt_version}</small></section>
      <section><h2>版本记录</h2>{data.history.map(r=><div className="kb-segment" key={r.release_id}><strong>V{r.edition} · {r.title}</strong>
        <small>{r.operator} · {new Date(r.created_at).toLocaleString('zh-CN')}</small>
        {r.evaluation_id && <a href={'/?view=releases&shop='+shop+'&evaluation='+r.evaluation_id+'#rsi'}>查看本版评测与审批</a>}
        {r.release_id===data.current.release_id ? <small>正在用于新事项</small> : <button disabled={busy}
          onClick={()=>run(async()=>switched(await request(base+'/'+r.release_id+'/rollback',{expected_parent:data.current.release_id})))}>恢复 V{r.edition}</button>}</div>)}</section>
    </div></div>}</main>;
}
