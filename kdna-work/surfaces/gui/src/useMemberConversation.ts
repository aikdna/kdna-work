import {useEffect,useRef,useState} from "react";
import {openMemberConversation,type MemberConversation} from "./api";

type Binding={key:string;status:"loading"|"ready"|"failed"|"readonly";conversation?:MemberConversation;error?:string};
/** One explicit member binding. Initialization never sends text or borrows a task attempt. */
export function useMemberConversation(context:string,projectId:string,memberId:string,active:boolean,writable=true){
  const key=JSON.stringify([context,projectId,memberId]);
  const [state,setState]=useState<Binding>({key:"",status:"loading"});
  const [retry,setRetry]=useState(0);
  const requests=useRef(new Map<string,Promise<MemberConversation>>());
  useEffect(()=>{
    if(!active||!projectId||!memberId||!writable){
      // A later reactivation must initialize again, not revive a formerly ready binding.
      setState({key,status:"loading"});return;
    }
    let live=true;
    setState({key,status:"loading"});
    let pending=requests.current.get(key);
    if(!pending){pending=openMemberConversation(projectId,memberId);requests.current.set(key,pending);}
    pending.then(conversation=>{if(live)setState({key,status:"ready",conversation});})
      .catch(error=>{if(live)setState({key,status:"failed",error:error instanceof Error?error.message:String(error)});})
      .finally(()=>{if(requests.current.get(key)===pending)requests.current.delete(key);});
    return()=>{live=false;};
  },[key,active,projectId,memberId,retry,writable]);
  // Eligibility can disappear without changing project/member IDs. Hide the old binding
  // during that render, before the effect clears state and cancels a pending response.
  return {...(!active||!projectId||!memberId?{key,status:"loading" as const}:!writable?{key,status:"readonly" as const}:state.key===key?state:{key,status:"loading" as const}),retry:()=>setRetry(value=>value+1)};
}
