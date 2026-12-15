import {useState} from 'react';
import {FileActions,FileDownloadLink,outputFileAction} from './LocalFileActions';
import type {ManualTarget} from './manual-publishing-api';

const copyHint = '在上传窗口底部的“文件名”框粘贴，再点“打开”。';

function CoverAction({fileUrl,action,children}:{fileUrl:string;action:'copy'|'directory'|'reveal';children:string}) {
  const [busy,setBusy] = useState(false);
  return <button type="button" className={action==='copy'?'primary manual-cover-copy':'text-button'} disabled={busy}
    onClick={async()=>{
      if(busy)return;
      setBusy(true);
      try {await outputFileAction(fileUrl,action,action==='copy'?`已复制此图完整路径。${copyHint}`:undefined);}
      finally {setBusy(false);}
    }}>{children}</button>;
}

export default function ManualCoverList({target}:{target:ManualTarget}) {
  if(target.covers?.length) return <div className="manual-cover-list">
    <div className="manual-cover-directory">
      <CoverAction fileUrl={target.covers[0].file_url} action="directory">{target.covers[0].directory_label?`打开${target.platform_name}封面文件夹`:'打开封面所在目录'}</CoverAction>
      {target.covers[0].directory_label&&<small>{target.covers[0].directory_label}</small>}
    </div>
    {target.covers.map(cover=><figure key={cover.key} className="manual-cover-purpose">
      <figcaption><strong>{cover.name}</strong><span className="manual-cover-spec">{cover.width<cover.height?'竖图':cover.width>cover.height?'横图':'方图'} {cover.ratio} · {cover.width} × {cover.height} 像素</span></figcaption>
      <img className="manual-cover" src={cover.file_url} alt={cover.name}/>
      {cover.file_name&&<p className="manual-cover-filename">文件：{cover.file_name}</p>}
      <p className="manual-muted">{cover.upload_hint}</p>
      {cover.adapted&&<small>已保留完整原图并调整画幅，可预览文字大小。</small>}
      <CoverAction fileUrl={cover.file_url} action="copy">复制此图完整路径</CoverAction>
      <p className="manual-cover-paste-hint">{copyHint}</p>
      <div className="local-file-actions"><CoverAction fileUrl={cover.file_url} action="reveal">定位此文件</CoverAction><FileDownloadLink fileUrl={cover.file_url}/></div>
    </figure>)}
  </div>;
  return target.cover_url?<><img className="manual-cover" src={target.cover_url} alt="本次封面"/><CoverAction fileUrl={target.cover_url} action="copy">复制此图完整路径</CoverAction><p className="manual-cover-paste-hint">{copyHint}</p><FileActions fileUrl={target.cover_url}/><p className="manual-muted">历史封面，请在官网核对裁切范围。</p></>:<p>本次未提供独立封面，可在官网选择。</p>;
}
