import {useCallback,useEffect,useRef,useState} from "react";
import {useTranslation} from "react-i18next";
import {getAssistantProjectAuthorities,grantAssistantProjectAuthority,revokeAssistantProjectAuthority,type AssistantProjectAuthority} from "../api";

/**
 * **项目现场的连续作业授权与撤回**（930 第 05 线 · 路线图阶段二第 05 行“撤销面在员工/项目现场同一处可发现”）。
 *
 * 缺口：连续作业（`project-local-trusted`）是在**项目会话的审批卡**里给出的，但撤回入口此前只挂在
 * 助手台的“项目持续授权”折叠区里（`AssistantProjectAuthorities`）——用户在工作现场给了授权，却要离开
 * 现场、去设置页里找那一条才能停止。这一件把**同一个后端合同**（`/v1/super-assistant/project-authorities`
 * 的读、grant、revoke）搬到**项目主页 → 设置**，只针对当前项目；用户不需要知道内部工具名，也不需要猜
 * “更多”在哪里，就能看到状态、并停止。
 *
 * 与助手台那份**同一合同、同一语义**：`revoke` 先失效再还原现场，历史成果保持可读；`grant` 只对空闲且
 * 属于自己的项目改策略，不放大文件夹、隔离或外发规则。这里只做**可发现性**，不新增任何许可。
 *
 * 失败语义（GUI AGENTS：不许把失败画成空/成功）：读失败 = **未知**（不是“没有授权”）；撤回/授权失败保留
 * 可重试，不显示成功外观；当前项目不在列表里 = 仍按默认**每条操作先问你**（后端默认，不是我们放宽）。
 */
export function ProjectAuthorityControl({projectId,managed}:{projectId:string;managed:boolean}) {
  const {t}=useTranslation();
  const [row,setRow]=useState<AssistantProjectAuthority|null>(null);
  // 读失败与动作失败分开：读失败＝整块未知（可重试）；撤回/授权失败＝**保留这一行**，只把后端那句话
  // 显出来，让用户能在原处再试，绝不因为一次失败就把状态折叠成“未知”或假装成功。
  const [loading,setLoading]=useState(true),[loadError,setLoadError]=useState(false),[actionError,setActionError]=useState(false),[busy,setBusy]=useState(false);
  const [confirm,setConfirm]=useState(false),[notice,setNotice]=useState("");
  const alive=useRef(true),generation=useRef(0),mutation=useRef(false);
  const load=useCallback(async()=>{
    if(mutation.current)return;
    const ticket=++generation.current;setLoading(true);setLoadError(false);setActionError(false);
    try{const next=await getAssistantProjectAuthorities();
      if(alive.current&&ticket===generation.current)setRow(next.find(entry=>entry.project_id===projectId)||null);}
    catch{if(alive.current&&ticket===generation.current)setRow(null),setLoadError(true);}
    finally{if(alive.current&&ticket===generation.current)setLoading(false);}
  },[projectId]);
  useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;generation.current++;};},[load]);
  const mutate=async(kind:"revoke"|"grant")=>{
    if(mutation.current)return;
    mutation.current=true;++generation.current;setBusy(true);setActionError(false);setNotice("");
    try{
      if(kind==="revoke"){await revokeAssistantProjectAuthority(projectId);
        if(alive.current){setRow(previous=>previous?{...previous,execution_policy:"ask",can_revoke:false,running:false}:null);setConfirm(false);setNotice(t("projectAuthority.revoked"));}}
      else{await grantAssistantProjectAuthority(projectId);
        if(alive.current){setRow(previous=>previous?{...previous,execution_policy:"project-local-trusted",can_revoke:true}:null);setNotice(t("projectAuthority.granted"));}}
    }
    catch{if(alive.current)setActionError(true);}
    finally{mutation.current=false;if(alive.current)setBusy(false);}
  };
  // 只有超级助手管理的项目才走这条持续授权；普通向导项目不属于它，不在这里编一个授权状态。
  if(!managed)return null;
  const trusted=row?.execution_policy==="project-local-trusted";
  return <section className="project-authority" data-testid="project-authority" aria-label={t("projectAuthority.title")}>
    <h2>{t("projectAuthority.title")}</h2>
    <p className="project-detail-muted">{t("projectAuthority.scope")}</p>
    {loading?<p role="status">{t("projectAuthority.loading")}</p>:loadError?<>
      <p role="alert">{t("projectAuthority.failed")}</p>
      <button type="button" className="project-text-action" disabled={busy} onClick={()=>void load()}>{t("common.retry")}</button>
    </>:<>
      {notice&&<p role="status">{notice}</p>}
      {actionError&&<p role="alert">{t("projectAuthority.actionFailed")}</p>}
      {trusted?<>
        <p>{t("projectAuthority.trusted")}</p>
        <p className="project-detail-muted">{t(row?.running?"projectAuthority.running":"projectAuthority.idle")}</p>
        {row?.workspace&&<dl className="project-home-settings"><dt>{t("projectAuthority.folder")}</dt><dd className="break-all">{row.workspace}</dd></dl>}
        {confirm?<>
          <p>{t("projectAuthority.confirm")}</p>
          <div className="project-authority-actions">
            <button type="button" className="project-text-action" disabled={busy} onClick={()=>void mutate("revoke")}>{t(busy?"projectAuthority.revoking":"projectAuthority.stopRevoke")}</button>
            <button type="button" className="project-text-action" disabled={busy} onClick={()=>setConfirm(false)}>{t("common.cancel")}</button>
          </div>
        </>:<button type="button" className="project-text-action" disabled={busy||!row?.can_revoke} onClick={()=>setConfirm(true)}>{t("projectAuthority.revoke")}</button>}
      </>:<>
        <p>{t("projectAuthority.untrusted")}</p>
        <button type="button" className="project-text-action" disabled={busy} onClick={()=>void mutate("grant")}>{t(busy?"projectAuthority.granting":"projectAuthority.grant")}</button>
      </>}
    </>}
  </section>;
}
