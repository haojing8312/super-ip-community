import { useEffect, useRef, useState } from "react";
import { api } from "./api";

const root="/production/template-library/local-motion";
const headers={"X-Community-Settings":"1"};
type Entry={id:string; name:string; version:string; visible:boolean; ids:string[];
  aspects:string[]; modes:string[]; minimum:number; maximum:number; roles:string[]};
type Catalog={items:Entry[]; duplicate?:boolean; revision?:string};
const shape=(ratio:string)=>ratio==="portrait"?"竖屏":"横屏";
const role=(key:string)=>({"text.subtitles":"字幕","audio.primary":"口播音频","video.presenter":"人物视频","image.photo":"照片","video.footage":"视频素材"} as Record<string,string>)[key]||key;
export function MotionGitLibrary({initial, busy, onBusy, onClose, aspect}:{
  initial?:File;busy:boolean;onBusy:(value:boolean)=>void;onClose:()=>void;aspect?:string;
}){
  const [rows,setRows]=useState<Entry[]>([]);
  const [file,setFile]=useState<File|undefined>(initial);
  const [message,setMessage]=useState("");
  const [error,setError]=useState("");
  const [reading,setReading]=useState(true);
  const [target,setTarget]=useState("");
  const [selected,setSelected]=useState("");
  const input=useRef<HTMLInputElement>(null);
  const sample=useRef<HTMLInputElement>(null);
  const status=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const controller=new AbortController();
    api<Catalog>(root,{headers,signal:controller.signal}).then(value=>setRows(value.items)).catch(()=>{
      if(!controller.signal.aborted)setError("无法读取本机模板，请重新打开。");
    }).finally(()=>setReading(false));
    return ()=>controller.abort();
  },[]);
  useEffect(()=>{if(message||error)status.current?.scrollIntoView({block:"nearest"});},[message,error]);
  function choose(value?:File){
    if(!value||busy)return;
    setMessage(""); setError(""); setFile(undefined);
    if(!/\.(motion|zip)$/i.test(value.name)||!value.size||value.size>192*1024*1024){
      setError("请选择 192 MB 以内的 .motion 原包或官网 ZIP 兼容包。");return;
    }
    setFile(value);
  }
  async function run(fn:()=>Promise<void>){
    if(busy||reading)return;
    onBusy(true);setError("");setMessage("正在检查文件和版本，请稍候…");
    try{
      await fn();
      window.dispatchEvent(new Event("community-motion-changed"));
    }catch(e){
      setMessage("");setError(e instanceof Error?e.message:"操作未完成，请重试。");
    }finally{onBusy(false);}
  }
  const send=(endpoint:string,value:File)=>api<Catalog>(endpoint,{method:"POST",
      headers:{...headers,"Content-Type":"application/octet-stream"},body:value,signal:AbortSignal.timeout(600000)});
  async function install(){
    if(!file)return;
    await run(async()=>{
      const result=await send(root,file);
      const row=result.items.find(x=>x.id===result.revision);
      setFile(undefined);setRows(result.items);setSelected(result.revision||"");
      const mismatch=row && aspect && aspect!=="all" && !row.aspects.includes(aspect);
      setMessage((result.duplicate?"已在模板库中，无需重复导入。":"已导入「"+row?.name+"」。")+
        (mismatch?"本次画幅不匹配，请切换画幅后选用。":"返回剪辑效果，按画幅和素材条件选用。"));
    });
  }
  function toggle(row:Entry){
    void run(async()=>{
      const result=await api<Catalog>(root+"/"+row.id+"/visibility?visible="+!row.visible,{method:"PUT",headers});
      setRows(result.items);setMessage(row.visible?"已从新任务中隐藏，历史任务保留原版。":"已恢复，可用于新任务。");
    });
  }
  return <div className="mg-local">
    <p className="mg-note">请使用本人从官网下载的原包。包内可能含密钥，仅在本机加密保存，勿转发。</p>
    <input ref={input} hidden type="file" accept=".motion,.zip" aria-label="选择 MotionGit 原包" onChange={e=>{choose(e.target.files?.[0]);e.target.value="";}}/>
    <input ref={sample} hidden type="file" accept=".mp4" aria-label="选择本机样片" onChange={e=>{
      const video=e.target.files?.[0];e.target.value="";
      if(!video||!target)return;
      if(!video.size||video.size>128*1024*1024||!video.name.toLowerCase().endsWith(".mp4")){
        setError("请选择 128 MB 以内的 MP4 文件。");return;
      }
      void run(async()=>{await send(root+"/"+target+"/preview",video);setMessage("样片已保存在本机，预览最多显示前 60 秒。");});
    }}/>
    <button type="button" className="mg-drop" disabled={busy}
      onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();e.stopPropagation();
        if(e.dataTransfer.files.length===1)choose(e.dataTransfer.files[0]);else setError("一次请选择一个模板。");}}
      onClick={()=>input.current?.click()}>
      <strong>{file?file.name:"点击选择或拖入 .motion 文件"}</strong>
      <span>{file?"重新选择":"支持官网 ZIP 兼容包，无需解压 · 最大 192 MB"}</span>
    </button>
    <p className="mg-explain">需安装 Node.js 22 或更新版本。确认后，工作台会使用官方工具核对签名、画幅和素材要求，可能联网验证授权。首次制作时按模板需要准备依赖。</p>
    <div className="mg-actions"><button className="mg-import" type="button" onClick={()=>void install()} disabled={!file||busy||reading}>{busy?"处理中…":"确认并导入"}</button>
      <button type="button" disabled={busy} onClick={onClose}>返回工作台</button></div>
    <div ref={status} className="mg-feedback" role={error?"alert":"status"}>{error||message}</div>
    <div className="mg-list-title">本机模板 <span>{rows.length} 个版本</span></div>
    {reading?<p>正在读取…</p>:!rows.length?<p>还没有导入模板。导入一次后，可在一键成片、逐步制作和 AI 剪辑中重复使用。</p>:null}
    {rows.map(row=><div key={row.id} className={"mg-record"+(selected===row.id?" mg-new":"")}>
      <div className="mg-record-heading"><strong>{row.name}</strong><button type="button" disabled={busy} onClick={()=>toggle(row)}>{row.visible?"隐藏此版本":"恢复此版本"}</button></div>
      <p>{row.version} · {row.aspects.map(shape).join(" / ")} · {row.minimum===row.maximum?row.minimum:row.minimum+"–"+row.maximum} 秒 · {row.modes.map(m=>m==="presenter"?"人物视频":"纯配音").join(" / ")}</p>
      {row.roles.length>0&&<p>所需素材：{row.roles.map(role).join("、")}</p>}
      {row.visible&&<div className="mg-actions">{row.ids.map((id,i)=><button key={id} type="button" disabled={busy} onClick={()=>{setTarget(id);sample.current?.click();}}>设置{shape(row.aspects[i])}样片</button>)}</div>}
    </div>)}
  </div>;
}
