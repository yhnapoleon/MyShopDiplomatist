import React from 'react';
import {Ruler} from 'lucide-react';

export function BodyRangeTable({ranges, matches=[]}){
  const ordered=Object.entries(ranges).sort(([,a],[,b])=>a[0]-b[0]||a[2]-b[2]);
  return <table className="body-range-table">
    <caption>店铺示例选码参考 · 人体尺寸</caption>
    <thead><tr><th>尺码</th><th>身高（cm）</th><th>体重（kg）</th></tr></thead>
    <tbody>{ordered.map(([size,[minH,maxH,minW,maxW]])=>
      <tr key={size} data-match={matches.includes(size)}>
        <th scope="row">{size}</th><td>{minH}–{maxH}</td><td>{minW}–{maxW}</td>
      </tr>)}</tbody>
  </table>;
}

export function BodyFitCard({fit}){
  if(!Array.isArray(fit?.matches))return <p>这条记录缺少选码核对结果，可以重新询问本款尺码。</p>;
  const matched=fit.matches.length>0;
  return <section className="body-fit-card" aria-label="身高体重选码核对">
    <header><Ruler size={17}/><strong>{fit.title}</strong></header>
    <p>身高 {fit.height_cm} cm · 体重 {fit.weight_kg} kg</p>
    {matched?<div>同时符合两项范围　<b>{fit.matches.join(' / ')}</b></div>:
      <div>{fit.status==='outside_table'?'没有尺码同时覆盖这组身高和体重。':'这款仅提供成衣实测尺寸。'} 可按合身衣物的{fit.reference}继续核对。</div>}
    {Object.keys(fit.ranges||{}).length>0&&<details><summary>查看本款身高体重参考表</summary>
      <BodyRangeTable ranges={fit.ranges} matches={fit.matches}/></details>}
  </section>;
}
