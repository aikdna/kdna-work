import {useCallback,useEffect,useRef,useState} from "react";
import {useTranslation} from "react-i18next";
import {getAssistantProjectAuthorities,grantAssistantProjectAuthority,revokeAssistantProjectAuthority,type AssistantProjectAuthority} from "../api";

export function AssistantProjectAuthorities() {
  const {t}=useTranslation();
  const [rows,setRows]=useState<AssistantProjectAuthority[]>([]);
  const [loading,setLoading]=useState(true),[error,setError]=useState(false),[busy,setBusy]=useState("");
  const [confirm,setConfirm]=useState(""),[revoked,setRevoked]=useState(false),[granted,setGranted]=useState("");
  const generation=useRef(0),alive=useRef(true),mutation=useRef(false);
  const refresh=useCallback(async()=>{
    if(mutation.current)return;
    const ticket=++generation.current;setLoading(true);setError(false);
    try{const next=await getAssistantProjectAuthorities();if(alive.current&&ticket===generation.current)setRows(next);}
    catch{if(alive.current&&ticket===generation.current)setError(true);}
    finally{if(alive.current&&ticket===generation.current)setLoading(false);}
  },[]);
  useEffect(()=>{alive.current=true;void refresh();return()=>{alive.current=false;generation.current++;};},[refresh]);
  const grant=async(id:string)=>{
    if(mutation.current)return;mutation.current=true;++generation.current;setBusy(id);setError(false);setGranted("");
    try{
      await grantAssistantProjectAuthority(id);
      if(alive.current){setRows(previous=>previous.map(row=>row.project_id===id?{...row,execution_policy:"project-local-trusted",can_revoke:true}:row));setGranted(id);}
    }
    catch{if(alive.current)setError(true);}
    finally{mutation.current=false;if(alive.current)setBusy("");}
  };
  const revoke=async(id:string)=>{
    if(mutation.current)return;mutation.current=true;++generation.current;setBusy(id);setError(false);setRevoked(false);setGranted("");
    try{await revokeAssistantProjectAuthority(id);if(alive.current){setRows(previous=>previous.filter(row=>row.project_id!==id));setConfirm("");setRevoked(true);}}
    catch{if(alive.current)setError(true);}
    finally{mutation.current=false;if(alive.current)setBusy("");}
  };
  return <section className="assistant-authorities" data-testid="assistant-project-authorities">
    <p>{t("assistantDesk.authorityScope")}</p>
    <button className="assistant-text-button" disabled={loading||!!busy} onClick={()=>void refresh()}>{t("common.refresh")}</button>
    {loading?<p role="status">{t("common.loading")}</p>:error?<p role="alert">{t("assistantDesk.authorityFailed")}</p>:rows.length===0?<p>{t("assistantDesk.authorityEmpty")}</p>:null}
    {revoked&&<p role="status">{t("assistantDesk.authorityRevoked")}</p>}
    {rows.map(row=><div className="assistant-authority" key={row.project_id}>
      <strong>{row.title}</strong><p>{t(row.running?"assistantDesk.authorityRunning":"assistantDesk.authorityIdle")}</p>
      <details><summary>{t("assistantDesk.authorityFolder")}</summary><p className="break-all">{row.workspace}</p></details>
      {/* The confirmation has to survive the row switching to the authorized branch. */}
      {granted===row.project_id&&<p role="status">{t("assistantDesk.authorityGranted")}</p>}
      {row.execution_policy!=="project-local-trusted"?<>
        <p className="text-muted">{t("assistantDesk.authorityAsksEachAction")}</p>
        <button className="btn" disabled={!!busy} data-testid="authority-grant" onClick={()=>void grant(row.project_id)}>{t(busy===row.project_id?"common.loading":"assistantDesk.authorityGrant")}</button>
      </>:confirm===row.project_id?<>
        <p>{t("assistantDesk.authorityConfirm")}</p>
        <div className="assistant-form-actions"><button className="btn" disabled={!!busy} onClick={()=>void revoke(row.project_id)}>{t(busy===row.project_id?"common.loading":"assistantDesk.authorityStopRevoke")}</button><button className="assistant-text-button" disabled={!!busy} onClick={()=>setConfirm("")}>{t("common.cancel")}</button></div>
      </>:<button className="assistant-text-button" disabled={!!busy||!row.can_revoke} onClick={()=>setConfirm(row.project_id)}>{t("assistantDesk.authorityRevoke")}</button>}
    </div>)}
  </section>;
}
