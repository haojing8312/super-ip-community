import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import TemplateBrowser from '../src/TemplateBrowser';
import type { EditEffect } from '../src/edit-effects-api';
import '../src/style.css';
import '../src/reference-app.css';
import '../src/production-studio.css';
import '../src/unified-theme.css';
import '../src/production/edit-effects.css';

function SourcePreview() {
  const [items,setItems]=useState<EditEffect[]>([]),[selected,setSelected]=useState<string[]>([]),[source,setSource]=useState('none'),[error,setError]=useState('');
  const load=()=>fetch('/api/preview/catalog').then(r=>{if(!r.ok)throw Error('目录暂时无法读取');return r.json();}).then(x=>{setItems(x.items);setError('');}).catch(e=>setError(String(e)));
  useEffect(()=>{void load()},[]);
  return <main className="pd-studio" style={{padding:'26px 34px 70px',maxWidth:1680,margin:'0 auto'}}>
    <div style={{display:'flex',alignItems:'center',justifyContent:'space-between',gap:20,padding:'12px 0 24px',color:'#aab2a8',fontSize:12}}>
      <span><strong style={{color:'#dfc38d'}}>超级 IP 工作台 · 源码体验预览</strong>　独立窗口，仅查看和选模板，不提交制作任务</span>
      <label>查看不同来源状态　<select aria-label="预览来源状态" value={source} onChange={e=>setSource(e.target.value)} style={{background:'#20251f',color:'#dedfd5',padding:8,border:'1px solid #454d3e',borderRadius:6}}><option value="none">未选择素材</option><option value="presenter">人物视频 · 04:08</option><option value="narration">配音 · 04:08</option></select></label>
    </div>
    {error&&<p role="alert">{error}</p>}
    <section className="ee-studio ae-effects-workspace"><TemplateBrowser items={items} selected={selected} onChoose={id=>setSelected(previous=>previous.includes(id)?previous.filter(x=>x!==id):[...previous,id].slice(0,8))}
      hasSource={source!=='none'} mode={source==='none'?undefined:source as 'presenter'|'narration'} duration={source==='none'?undefined:248.08} sourceLabel={source==='presenter'?'人物视频来源':'配音来源'}
      storageKey="source-preview" active={true} onSync={()=>void load()}/></section>
  </main>;
}
ReactDOM.createRoot(document.getElementById('root')!).render(<SourcePreview/>);
