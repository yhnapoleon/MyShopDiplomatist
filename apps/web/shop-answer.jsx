import React,{useMemo} from 'react';
import MarkdownIt from 'markdown-it';

const format=new MarkdownIt({html:false,linkify:false,breaks:true})
  .disable(['image','link','autolink','html_block','html_inline']);
export function ShopAnswer({text}){
 const html=useMemo(()=>format.render(text||''),[text]);
 return <div className="shop-answer" dangerouslySetInnerHTML={{__html:html}}/>;
}
