import type { ArtifactInfo, ProjectDetail } from "./api";

export interface RailArtifact extends ArtifactInfo {
  sourceSessionId?: string;
  provenance?: string;
  registered?: boolean;
  report?: boolean;
}

/** Registered records only. Folder scans, extensions and the selected chat never establish delivery. */
export function projectArtifactsOf(detail: ProjectDetail | undefined, memberId?: string): RailArtifact[] {
  if (!detail) return [];
  return detail.project.artifacts.filter(record => !memberId || record.produced_by === memberId).map(record => {
    const task = detail.project.tasks.find(candidate => candidate.id === record.task_id);
    const exactRuns = (task?.runs || []).filter(run => run.artifact === record.path && !!run.session_id);
    const sessions = [...new Set(exactRuns.map(run => run.session_id!))];
    const reportSession = task?.report?.artifacts?.includes(record.id) ? task.report.evidence?.session_id : undefined;
    const identityMatches = (sid: string) => {
      const parts = sid.split("#");
      return parts.length === 4 && parts[0] === detail.project.id && parts[1] === record.produced_by
        && parts[2] === record.task_id && !!parts[3];
    };
    const member = [...detail.members, ...(detail.archived_members || [])].find(person => person.id === record.produced_by);
    const sourceFields = [record.source_session_id, record.source_turn_id, record.source_kind, record.source_path];
    // Only entirely absent/empty fields are legacy. Partial or malformed new
    // provenance must never become permission to use an old report's source.
    const explicit = sourceFields.some(value => value !== undefined && value !== "");
    let sourceSessionId: string | undefined;
    let report = false;
    if (explicit) {
      const declared = record.source_session_id;
      const sourcePath = record.source_path;
      if (member && sourceFields.every(value => typeof value === "string" && value.length > 0)
          && typeof declared === "string" && /^[a-f0-9]{32}$/.test(record.source_turn_id || "")
          && typeof sourcePath === "string" && !sourcePath.includes("\0")
          && /^(?:\/|[A-Za-z]:[\\/]|\\\\[^\\])/.test(sourcePath)) {
        if (record.source_kind === "member_conversation" && record.task_id === ""
            && declared === `${detail.project.id}#${record.produced_by}#conversation`
            && member.conversation_session_id === declared) {
          sourceSessionId = declared;
        } else if (record.source_kind === "task_attempt" && task && identityMatches(declared)) {
          const sourceRuns = (task.runs || []).filter(run => run.session_id === declared);
          if (sourceRuns.length === 1 && (!reportSession || reportSession === declared)) {
            sourceSessionId = declared;
            // A report is snapshotted too; its run retains the original host
            // report path. report.artifacts also contains ordinary deliverables.
            report = sourceRuns[0].artifact === sourcePath || sourceRuns[0].artifact === record.path;
          }
        }
      }
    } else {
      // Legacy report ID/evidence or an unambiguous exact path match only.
      const candidate = sessions.length > 1 || (reportSession && sessions.length === 1 && reportSession !== sessions[0])
        ? undefined : reportSession || sessions[0];
      sourceSessionId = candidate && identityMatches(candidate) ? candidate : undefined;
      report = exactRuns.length > 0;
    }
    return {
      name: record.path.split("/").pop() || record.path, path: record.path,
      kind: record.kind === "text/markdown" ? "markdown" : record.kind,
      size: 0, modified_at: 0, registered: true, report,
      sourceSessionId, provenance: [task?.title, member?.name].filter(Boolean).join(" · "),
    };
  });
}
