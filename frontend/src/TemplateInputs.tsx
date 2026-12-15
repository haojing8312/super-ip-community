import { useRef, useState } from 'react';
import { editEffectsApi } from './edit-effects-api';

export default function TemplateInputs({id,disabled,onError}:{id:string;disabled:boolean;onError:(error:unknown)=>void}) {
  const picker=useRef<HTMLInputElement>(null);
  const [items,setItems]=useState<{name:string;sha256:string;size:number}[]>([]),[busy,setBusy]=useState(false);
  async function load(){try{setItems((await editEffectsApi.inputs(id)).items)}catch(error){onError(error)}}
  async function upload(file?:File){if(!file||disabled||busy)return;setBusy(true);try{
    if(file.size>2*1024*1024)throw new Error('补充 JSON 资料不能超过2MB。');
    setItems((await editEffectsApi.uploadInput(id,file)).items);
  }catch(error){onError(error)}finally{setBusy(false);if(picker.current)picker.current.value=''}}
  async function clear(){setBusy(true);try{setItems((await editEffectsApi.clearInputs(id)).items)}catch(error){onError(error)}finally{setBusy(false)}}
  return <details className="ee-template-inputs" onToggle={event=>{if(event.currentTarget.open)void load()}}>
    <summary>可选补充资料</summary>
    <p className="ee-caption">仅在模板要求 JSON 数据（如带时间的双语歌词）时添加。每次开始剪辑时会保留本次资料，之后更换不影响已有任务。</p>
    <input ref={picker} type="file" accept=".json,application/json" hidden aria-label="选择模板补充资料" onChange={event=>void upload(event.target.files?.[0])}/>
    <button type="button" className="pd-secondary" disabled={disabled||busy} onClick={()=>picker.current?.click()}>{busy?'正在保存…':'添加 JSON 资料'}</button>
    {items.length>0&&<><ul>{items.map(item=><li key={item.name}>{item.name}</li>)}</ul><button type="button" className="pd-text-button" disabled={disabled||busy} onClick={()=>void clear()}>清空下次使用的补充资料</button></>}
  </details>;
}
