// Modular API client for Workspace Safe sandbox autonomy profile.
// Kept isolated in src/api/workspaceSafe.ts so integrators can wire it cleanly
// without touching src/api.ts.

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string) ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP) ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string) ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN) ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
}

export type WorkspaceSafeProfileName = "standard" | "workspace_safe";

export interface WorkspaceSafeBoundaryItem {
  id: string;
  zh: string;
  en: string;
}

export interface WorkspaceSafeSettings {
  local_sandbox: boolean;
  sandbox_auto_run: boolean;
  sandbox_auto_write: boolean;
  context_prune: boolean;
}

export interface WorkspaceSafeInvariants {
  require_seatbelt_for_auto_shell: boolean;
  block_outbound_network_auto: boolean;
  block_outside_workspace_auto: boolean;
  block_destructive_delete_auto: boolean;
  block_credential_env_auto: boolean;
}

export interface WorkspaceSafeSummary {
  title_zh: string;
  title_en: string;
  tagline_zh: string;
  tagline_en: string;
  allowed_automatically: WorkspaceSafeBoundaryItem[];
  always_requires_approval: WorkspaceSafeBoundaryItem[];
}

export interface WorkspaceSafeStatusResponse {
  ok: boolean;
  profile: WorkspaceSafeProfileName;
  scope?: "global" | "session";
  session_id?: string | null;
  sandbox_available?: boolean;
  sandbox_active?: boolean;
  settings: WorkspaceSafeSettings;
  invariants: WorkspaceSafeInvariants;
  summary: WorkspaceSafeSummary;
  allowed_automatically?: WorkspaceSafeBoundaryItem[];
  always_requires_approval?: WorkspaceSafeBoundaryItem[];
  profiles?: WorkspaceSafeProfileName[];
  code?: string;
  error?: string;
}

export function isZhLocale(language?: string): boolean {
  return (language || "zh").toLowerCase().startsWith("zh");
}

export const DEFAULT_WORKSPACE_SAFE_BOUNDARIES: Record<
  WorkspaceSafeProfileName,
  WorkspaceSafeSummary
> = {
  standard: {
    title_zh: "标准确认档",
    title_en: "Standard",
    tagline_zh: "写入文件与终端命令均逐条确认",
    tagline_en: "Ask before every file write and shell command",
    allowed_automatically: [
      {
        id: "workspace_read",
        zh: "工作区内文件读取与只读检查",
        en: "Read-only file inspection inside the workspace",
      },
    ],
    always_requires_approval: [
      {
        id: "workspace_write",
        zh: "工作区内新建或修改文件",
        en: "Creating or editing files in the workspace",
      },
      {
        id: "shell_commands",
        zh: "所有终端命令执行",
        en: "All terminal / shell commands",
      },
      {
        id: "outbound_network",
        zh: "外发网络请求与远程写入（curl/wget/ssh/git push 等）",
        en: "Outbound network requests and external sends",
      },
      {
        id: "outside_workspace",
        zh: "工作区目录之外的路径读写",
        en: "Path access or writes outside the workspace",
      },
      {
        id: "destructive_delete",
        zh: "删除文件、批量/破坏性删除与权限变更",
        en: "File deletion, bulk deletes, and permission changes",
      },
      {
        id: "credential_env",
        zh: "凭据、密钥、钥匙串与环境变量访问",
        en: "Credentials, secrets, Keychain, and env-var access",
      },
    ],
  },
  workspace_safe: {
    title_zh: "工作区安全自主档",
    title_en: "Workspace Safe",
    tagline_zh: "工作区内自动读写 · 联网/删改/工作区外仍须确认",
    tagline_en: "Auto read/write in workspace · Network, deletes & outside paths still ask",
    allowed_automatically: [
      {
        id: "workspace_read",
        zh: "工作区内非敏感文件读取与检索",
        en: "Non-sensitive file reading and search inside the workspace",
      },
      {
        id: "workspace_write",
        zh: "工作区内受控新建与修改（write_file/replace_in_file 及沙箱内 mkdir/cp/mv/touch）",
        en: "Controlled workspace edits (write_file/replace_in_file and sandboxed mkdir/cp/mv/touch)",
      },
      {
        id: "sandboxed_readonly_shell",
        zh: "Seatbelt 沙箱内只读白名单命令（无网络、无管道与重定向）",
        en: "Seatbelt-sandboxed read-only commands (no network, no shell operators)",
      },
      {
        id: "context_prune",
        zh: "长对话自动清理陈旧工具输出以保持流畅",
        en: "Automatic pruning of stale tool outputs in long sessions",
      },
    ],
    always_requires_approval: [
      {
        id: "outbound_network",
        zh: "外发网络请求与远程发送（curl/wget/ssh/git push/邮件/消息等）",
        en: "Outbound network requests and external sends (curl/wget/ssh/git push/email/messaging)",
      },
      {
        id: "outside_workspace",
        zh: "工作区目录之外的任何路径读写或符号链接越界",
        en: "Any path access, write, or symlink escape outside the workspace directory",
      },
      {
        id: "destructive_delete",
        zh: "删除文件、批量/破坏性删除与权限/软链变更（rm/unlink/chmod/ln 等）",
        en: "File deletion, bulk/destructive deletes, and permission/symlink changes (rm/unlink/chmod/ln)",
      },
      {
        id: "credential_env",
        zh: "凭据、密钥、钥匙串与环境变量访问（pass/gpg/security/env/.env/.ssh 等）",
        en: "Credentials, secrets, Keychain, and env-var access (pass/gpg/security/env/.env/.ssh)",
      },
      {
        id: "unsandboxed_shell",
        zh: "未进 Seatbelt 沙箱的命令、解释器执行或含管道/重定向的复合命令",
        en: "Any shell command outside macOS Seatbelt sandbox, interpreters, or compound shell commands",
      },
    ],
  },
};

export async function getWorkspaceSafeStatus(opts?: {
  sessionId?: string;
}): Promise<WorkspaceSafeStatusResponse> {
  const params = new URLSearchParams();
  if (opts?.sessionId) params.set("session_id", opts.sessionId);
  const query = params.toString() ? `?${params.toString()}` : "";
  const res = await authedFetch(`${httpBase()}/v1/workspace-safe${query}`);
  const data = (await res.json().catch(() => ({
    ok: false,
    code: "invalid_response",
  }))) as WorkspaceSafeStatusResponse;
  if (!res.ok || data.ok === false) {
    const code = data?.code || `HTTP ${res.status}`;
    throw new Error(code);
  }
  return data;
}

export async function setWorkspaceSafeProfile(params: {
  profile: WorkspaceSafeProfileName;
  sessionId?: string;
  persist?: boolean;
}): Promise<WorkspaceSafeStatusResponse> {
  const body: Record<string, unknown> = { profile: params.profile };
  if (params.sessionId) body.session_id = params.sessionId;
  if (typeof params.persist === "boolean") body.persist = params.persist;
  const res = await authedFetch(`${httpBase()}/v1/workspace-safe`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = (await res.json().catch(() => ({
    ok: false,
    code: "invalid_response",
  }))) as WorkspaceSafeStatusResponse;
  if (!res.ok || data.ok === false) {
    const code = data?.code || `HTTP ${res.status}`;
    throw new Error(code);
  }
  return data;
}
