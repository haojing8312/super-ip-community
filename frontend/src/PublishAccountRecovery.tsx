import { useEffect, useRef, useState } from "react";
import { api } from "./api";

type Login = { id: string; platform: string; status: string; message: string; account?: { id: string; nickname: string } };
export default function PublishAccountRecovery({ active: visible = true, allowReauthorize = false, target, onChanged, onError }: {
  active?: boolean;
  allowReauthorize?: boolean;
  target: { platform: string; account_id: string; account_name: string; error?: string | {code?: string;message?: string} };
  onChanged: () => void; onError: (error: unknown) => void;
}) {
  const [login, setLogin] = useState<Login | null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const latest = useRef({onChanged,onError}); latest.current={onChanged,onError};
  const code = typeof target.error === "object" ? target.error?.code : "";
  const relevant = allowReauthorize || ["platform_login_required","account_not_found","account_unavailable"].includes(code || "");
  useEffect(()=>{
    if (!visible || !login || login.status !== "waiting") return;
    let active=true,reading=false;
    const timer=window.setInterval(async()=>{
      if(reading)return; reading=true;
      try{
        const value=await api<Login>(`/publishing/browser/logins/${encodeURIComponent(login.id)}`);
        if(!active)return; setLogin(value);
        if(value.status==="authorized"){
          if(value.account?.id!==target.account_id) setMessage(`当前授权的是${value.account?.nickname || "其他账号"}。本次任务属于${target.account_name}，请重新授权原账号，或返回发布页选择新账号。`);
          else { setMessage("原账号已重新授权，可以重新准备并核对内容。"); latest.current.onChanged(); }
        }else setMessage(value.message);
      }catch(error){if(active)latest.current.onError(error);}finally{reading=false;}
    },2000);
    return()=>{active=false;window.clearInterval(timer);};
  },[visible,login?.id,login?.status,target.account_id,target.account_name]);
  if(!relevant)return null;
  const start=async()=>{
    if(busy)return;setBusy(true);setMessage("");
    try{const value=await api<Login>("/publishing/browser/logins",{method:"POST",body:JSON.stringify({platform:target.platform,account_id:target.account_id})});setLogin(value);setMessage(value.message);}
    catch(error){latest.current.onError(error);}finally{setBusy(false);}
  };
  const cancel=async()=>{
    if(!login)return;setBusy(true);
    try{await api(`/publishing/browser/logins/${encodeURIComponent(login.id)}`,{method:"DELETE"});setLogin(null);setMessage("授权已取消，可以稍后重新打开。");}
    catch(error){latest.current.onError(error);}finally{setBusy(false);}
  };
  return <div className="publish-account-recovery"><button type="button" className="secondary" disabled={busy || login?.status==="waiting"} onClick={()=>void start()}>重新授权此账号</button>
    {login?.status==="waiting" && <button type="button" className="text-button" disabled={busy} onClick={()=>void cancel()}>取消授权</button>}
    {message && <p className="publish-muted" role="status">{message}</p>}
  </div>;
}
