import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChannelsSection } from "./ChannelsSection";
import { initI18n } from "../../i18n";
import { INBOX_CHANGED } from "../../api";

initI18n(); // zh default, so t() resolves the real strings the user sees

// 渠道面 2026-09-20 — what the desktop page must never do:
//   · offer a channel that cannot hold a conversation (or a button for one that is not built);
//   · ask for anything beyond the descriptor's REQUIRED fields before connecting;
//   · show a green light without an answer from the service.
// Every field, sentence and reason below comes from the server payload — this test pins the
// component to that payload rather than to its own copy of the channel logic.

const FIELD = {
  key: "bot_token",
  label: "Bot token",
  secret: true,
  required: true,
  help: "From @BotFather — the only field you need.",
  placeholder: "123456:ABC-DEF…",
};
const ADVANCED = {
  key: "allowed_users",
  label: "Allowed user IDs (advanced)",
  secret: false,
  required: false,
  help: "Leave this EMPTY…",
  placeholder: "123456789",
};

function catalog(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    channels: [
      {
        name: "telegram",
        title: "Telegram",
        icon: "✈",
        blurb: "Two-way messaging with a Telegram bot.",
        logo: "telegram",
        brand_color: "#229ed9",
        connected: false,
        identity: "",
        status: "disconnected",
        status_reason: "",
        status_reason_text: "",
        last_probe_at: "",
        required_fields: [FIELD],
        optional_fields: [ADVANCED],
        instructions: ["Open Telegram.", "New bot.", "Copy the token."],
        setup_url: "https://t.me/BotFather",
        docs: "docs/channels/telegram.md",
        default_employee: "",
        contacts: [],
        contact: null,
        learned_users: {},
        ...overrides,
      },
    ],
    unsupported: [
      {
        name: "feishu",
        label: "飞书 / Lark",
        reason: "not_supported",
        reason_text: "not built yet",
        has_entry: false,
      },
      {
        name: "email",
        label: "邮件",
        reason: "one_way",
        reason_text: "can only send",
        has_entry: true,
      },
    ],
  };
}

type Reply = { ok: boolean; body: unknown; status?: number };

function stubFetch(replies: Record<string, Reply | (() => Reply)> = {}) {
  const calls: { url: string; body: string | undefined }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, body: init?.body ? String(init.body) : undefined });
    // LONGEST needle first: "/v1/channels" is a prefix of "/v1/channels/telegram/probe", and a
    // stub that answers the probe with the catalog would quietly test nothing.
    const ordered = Object.entries(replies).sort((a, b) => b[0].length - a[0].length);
    for (const [needle, reply] of ordered) {
      if (u.includes(needle)) {
        const r = typeof reply === "function" ? reply() : reply;
        return { ok: r.status ? r.status < 400 : true, status: r.status ?? 200, json: async () => r.body } as Response;
      }
    }
    return { ok: true, status: 200, json: async () => catalog() } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("渠道面 — only real channels, one field, honest lights", () => {
  it("renders the two-way channels and lists the rest as ⌀ with no button", async () => {
    stubFetch();
    render(<ChannelsSection />);
    await screen.findByTestId("channel-telegram");
    expect(screen.getByTestId("channel-connect-telegram")).toBeTruthy();

    const disclosure = screen.getByTestId("channels-unsupported-disclosure") as HTMLDetailsElement;
    expect(disclosure.open).toBe(false);
    expect(screen.getByTestId("channels-unsupported-head").textContent).toContain("更多平台支持说明");
    const feishu = screen.getByTestId("channel-unsupported-feishu");
    expect(feishu.querySelector("button")).toBeNull(); // no door that doesn't open
    expect(screen.getByTestId("channel-unsupported-email").querySelector("button")).toBeNull();
    expect(screen.getByText("双向长连接规划中")).toBeTruthy();
    expect(screen.getByText("当前支持作为单向发送连接器使用")).toBeTruthy();
    expect(disclosure.textContent).not.toContain("还没做——不给假入口");
  });

  it("asks for the REQUIRED field only and folds the rest until asked", async () => {
    stubFetch();
    render(<ChannelsSection />);
    await screen.findByTestId("channel-telegram");
    expect(screen.queryByTestId("channel-wizard-telegram")).toBeNull();

    fireEvent.click(screen.getByTestId("channel-connect-telegram")); // click 1
    const field = screen.getByTestId("channel-field-telegram-bot_token");
    expect(field).toBeTruthy();
    // the optional/advanced field is NOT part of the first step
    expect(screen.queryByTestId("channel-field-telegram-allowed_users")).toBeNull();

    fireEvent.click(screen.getByTestId("channel-advanced-toggle-telegram"));
    expect(screen.getByTestId("channel-field-telegram-allowed_users")).toBeTruthy();
    // …and the localized setup steps + official link ride next to the box
    expect(screen.getByTestId("channel-steps-telegram").textContent).toContain("@BotFather");
    expect(screen.getByTestId("channel-setup-link-telegram").getAttribute("href")).toBe(
      "https://t.me/BotFather",
    );
  });

  it("connect submits ONE field, then runs a real probe", async () => {
    const calls = stubFetch({
      "/v1/channels/telegram/connect": { ok: true, body: { ok: true, account: "@my_bot" } },
      "/v1/channels/telegram/probe": {
        ok: true,
        body: {
          ok: true,
          identity: "@my_bot",
          reason: "",
          message: "",
          detail: "",
          transport: "listening",
          checked_at: "2026-09-20T00:00:00Z",
        },
      },
    });
    render(<ChannelsSection />);
    await screen.findByTestId("channel-connect-telegram");
    fireEvent.click(screen.getByTestId("channel-connect-telegram"));
    const field = screen.getByTestId("channel-field-telegram-bot_token") as HTMLInputElement;
    // nothing to send yet: the required field is still empty, so the submit is inert
    expect((screen.getByTestId("channel-submit-telegram") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field, { target: { value: "123:ABC" } });
    fireEvent.submit(screen.getByTestId("channel-wizard-telegram"));

    await waitFor(() => {
      const connect = calls.find((c) => c.url.includes("/connect"));
      expect(connect?.body).toBe(JSON.stringify({ fields: { bot_token: "123:ABC" } }));
    });
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("/v1/channels/telegram/probe"))).toBe(true),
    );
  });

  it("a failed probe shows the NAMED reason — never a green light", async () => {
    const needsReauth = catalog({
      connected: true,
      identity: "@my_bot",
      status: "needs_reauth",
      status_reason: "invalid_token",
      status_reason_text: "the service rejected the token",
    });
    stubFetch({
      "/v1/channels": { ok: true, body: needsReauth },
      "/v1/channels/telegram/probe": {
        ok: true,
        body: {
          ok: false,
          identity: "",
          reason: "invalid_token",
          message: "the service rejected the token",
          detail: "Unauthorized",
          transport: "not_listening",
          checked_at: "2026-09-20T00:00:00Z",
        },
      },
    });
    render(<ChannelsSection />);
    // The light itself carries the server's verdict: a credential whose last REAL check failed is
    // 需要重连 (with the code), not "connected".
    const light = await screen.findByTestId("channel-status-telegram");
    expect(light.textContent).toContain("需要重连");
    expect(light.textContent).toContain("invalid_token");

    fireEvent.click(screen.getByTestId("channel-probe-telegram"));
    const result = await screen.findByTestId("channel-probe-result-telegram");
    expect(result.textContent).toContain("服务端拒绝了这个 token");
    expect(result.textContent).toContain("Unauthorized"); // the scrubbed provider detail survives
  });

  it("试聊 sends through the surface and reports the honest result", async () => {
    const connected = catalog({
      connected: true,
      identity: "@my_bot",
      status: "connected",
      contact: { user_id: "777", name: "Alice", target: "telegram:555", live: true },
      contacts: [{ user_id: "777", name: "Alice", target: "telegram:555", live: true }],
    });
    const calls = stubFetch({
      "/v1/channels": { ok: true, body: connected },
      "/v1/channels/telegram/test-message": {
        ok: true,
        body: { ok: true, target: "telegram:555", text: "hi", message_id: "1" },
      },
    });
    render(<ChannelsSection />);
    await screen.findByTestId("channel-test-telegram");
    expect(screen.getByTestId("channel-status-telegram").textContent).toContain("@my_bot");
    fireEvent.click(screen.getByTestId("channel-test-telegram"));
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("/v1/channels/telegram/test-message"))).toBe(true),
    );
    await screen.findByTestId("channel-test-result-telegram");
    expect(screen.getByTestId("channel-test-result-telegram").textContent).toContain("telegram:555");
  });

  it("keeps actions for saved Telegram configuration when receiving is unavailable", async () => {
    const calls = stubFetch({
      "/v1/channels": { ok: true, body: catalog({
        configured: true,
        connected: false,
        identity: "@saved_bot",
        inbound_status: "unavailable",
        status_reason: "inbound_unavailable",
        status_reason_text: "This build can send Telegram messages. Receiving requires a build with Telegram support.",
      }) },
      "/v1/channels/telegram/test-message": {
        ok: true, body: { ok: true, target: "telegram:555", message_id: "1" },
      },
    });
    render(<ChannelsSection />);

    const row = await screen.findByTestId("channel-telegram");
    const status = screen.getByTestId("channel-status-telegram");
    expect(status.textContent).toContain("接收不可用");
    expect(row.textContent).toContain("@saved_bot");
    expect(screen.queryByTestId("channel-connect-telegram")).toBeNull();
    expect(screen.getByTestId("channel-probe-telegram")).toBeTruthy();
    expect(screen.getByTestId("channel-remove-telegram")).toBeTruthy();
    fireEvent.click(screen.getByTestId("channel-test-telegram"));
    await waitFor(() =>
      expect(calls.some((call) => call.url.includes("/v1/channels/telegram/test-message"))).toBe(true),
    );
    expect((await screen.findByTestId("channel-test-result-telegram")).textContent).toBe("已发到 telegram:555。");
  });

  it("试聊 with nobody to talk to says exactly that", async () => {
    const connected = catalog({ connected: true, identity: "@my_bot", status: "connected" });
    stubFetch({
      "/v1/channels": { ok: true, body: connected },
      "/v1/channels/telegram/test-message": {
        ok: true,
        body: {
          ok: false,
          reason: "no_contact",
          error: "nobody has messaged this channel yet",
        },
      },
    });
    render(<ChannelsSection />);
    await screen.findByTestId("channel-test-telegram");
    fireEvent.click(screen.getByTestId("channel-test-telegram"));
    const result = await screen.findByTestId("channel-test-result-telegram");
    expect(result.textContent).toContain("还没有人给它发过消息");
  });
});


describe("channel catalog truth and recovery", () => {
  it.each([{}, null, {channels:[], unsupported:[], ok:false}, {channels:[], unsupported:{}}])(
    "does not turn malformed or refused successful HTTP bodies into an empty catalog: %j",
    async body => {
      let response: Reply = {ok:true, body};
      stubFetch({"/v1/channels": () => response});
      render(<ChannelsSection/>);
      expect((await screen.findByRole("alert")).textContent).toContain("暂时无法读取渠道列表");
      expect(screen.queryByTestId("channels-empty")).toBeNull();
      response={ok:true,body:catalog()};
      fireEvent.click(screen.getByRole("button",{name:"重试"}));
      expect(await screen.findByTestId("channel-connect-telegram")).toBeTruthy();
      expect(screen.queryByRole("alert")).toBeNull();
    },
  );

  it("shows a service read failure, not unsupported channels or an empty catalog", async () => {
    stubFetch({"/v1/channels":{ok:false,status:503,body:{}}});
    render(<ChannelsSection/>);
    expect((await screen.findByRole("alert")).textContent).toContain("暂时无法读取渠道列表");
    expect(screen.queryByTestId("channels-empty")).toBeNull();
    expect(screen.queryByTestId("channels-unsupported")).toBeNull();
  });

  it("offers only refresh for a real empty catalog and leaves unsupported entries non-actionable", async () => {
    const calls=stubFetch({"/v1/channels":{ok:true,body:{channels:[],unsupported:catalog().unsupported}}});
    render(<ChannelsSection/>);
    expect((await screen.findByTestId("channels-empty")).textContent).toContain("当前服务未提供可配置的聊天渠道。");
    expect(screen.getByTestId("channels-unsupported").querySelector("button")).toBeNull();
    fireEvent.click(screen.getByRole("button",{name:"刷新列表"}));
    await waitFor(() => expect(calls.length).toBe(2));
    expect(calls.every(call => !call.body)).toBe(true);
    expect(screen.queryByTestId("channels-list")).toBeNull();
  });

  it("keeps previous rows visibly stale on refresh failure and retry restores the current list", async () => {
    let response: Reply = {ok:true,body:catalog()};
    stubFetch({"/v1/channels":()=>response});
    render(<ChannelsSection/>);
    await screen.findByTestId("channel-telegram");
    response={ok:false,status:503,body:{}};
    fireEvent(window,new Event(INBOX_CHANGED));
    expect((await screen.findByRole("alert")).textContent).toContain("下面显示的是上次读取的结果");
    expect(screen.getByTestId("channel-telegram")).toBeTruthy();
    expect(screen.queryByTestId("channels-empty")).toBeNull();
    response={ok:true,body:catalog({title:"Telegram 已重新读取"})};
    fireEvent.click(screen.getByRole("button",{name:"重试"}));
    await screen.findByText("Telegram 已重新读取");
    expect(screen.queryByTestId("channels-refresh-error")).toBeNull();
  });
});

describe("Phase A first-class channels UX — pairing, transports, policies, Super Assistant strip", () => {
  function multiChannelCatalog(overrides: {
    feishu?: Record<string, unknown>;
    telegram?: Record<string, unknown>;
    slack?: Record<string, unknown>;
    default_dm_target?: { kind: "super_assistant" | "session"; session_id: string | null; label: string };
  } = {}) {
    return {
      default_dm_target: overrides.default_dm_target ?? {
        kind: "super_assistant",
        session_id: null,
        label: "超级助理（小王）",
      },
      channels: [
        {
          name: "feishu",
          title: "Feishu / Lark",
          icon: "🐦",
          blurb: "Two-way messaging with a Feishu or Lark bot over official long connection.",
          logo: "feishu",
          brand_color: "#3370ff",
          connected: true,
          inbound_ready: true,
          transport_mode: "websocket",
          requires_public_ip: false,
          dm_policy: "pairing",
          soul_policy: "local_soul",
          allow_soul_extraction: false,
          pending_pairings: [],
          identity: "飞书机器人",
          status: "connected",
          status_reason: "",
          status_reason_text: "",
          last_probe_at: "2026-12-03T00:00:00Z",
          required_fields: [
            { key: "app_id", label: "App ID", secret: false, required: true, help: "", placeholder: "cli_..." },
            { key: "app_secret", label: "App Secret", secret: true, required: true, help: "", placeholder: "••••" },
          ],
          optional_fields: [],
          instructions: ["Create Custom App."],
          setup_url: "https://open.feishu.cn/app",
          docs: "docs/channels/feishu.md",
          default_employee: "",
          contacts: [],
          contact: null,
          learned_users: {},
          ...(overrides.feishu || {}),
        },
        {
          name: "telegram",
          title: "Telegram",
          icon: "✈",
          blurb: "Two-way messaging with a Telegram bot.",
          logo: "telegram",
          brand_color: "#229ed9",
          connected: false,
          inbound_ready: false,
          transport_mode: "long_polling",
          requires_public_ip: false,
          dm_policy: "pairing",
          soul_policy: "local_soul",
          pending_pairings: [],
          identity: "",
          status: "disconnected",
          status_reason: "",
          status_reason_text: "",
          last_probe_at: "",
          required_fields: [FIELD],
          optional_fields: [ADVANCED],
          instructions: ["Open Telegram."],
          setup_url: "https://t.me/BotFather",
          docs: "docs/channels/telegram.md",
          default_employee: "",
          contacts: [],
          contact: null,
          learned_users: {},
          ...(overrides.telegram || {}),
        },
        {
          name: "slack",
          title: "Slack",
          icon: "💬",
          blurb: "Two-way messaging — one-click via kdna work Cloud, or a manual Slack app (Socket Mode).",
          logo: "slack",
          brand_color: "#611f69",
          connected: false,
          inbound_ready: false,
          transport_mode: "socket_mode",
          requires_public_ip: false,
          pending_pairings: [],
          identity: "",
          status: "disconnected",
          status_reason: "",
          status_reason_text: "",
          last_probe_at: "",
          required_fields: [
            { key: "bot_token", label: "Bot token", secret: true, required: true, help: "", placeholder: "xoxb-…" },
            { key: "app_token", label: "App token", secret: true, required: true, help: "", placeholder: "xapp-…" },
          ],
          optional_fields: [],
          instructions: ["Enable Socket Mode."],
          setup_url: "https://api.slack.com/apps",
          docs: "docs/channels/slack.md",
          default_employee: "",
          contacts: [],
          contact: null,
          learned_users: {},
          ...(overrides.slack || {}),
        },
      ],
      unsupported: [],
    };
  }

  it("renders Super Assistant default DM continuity strip, macOS sleep notice, and transport badges with zero dead Cloud copy", async () => {
    const body = multiChannelCatalog();
    stubFetch({ "/v1/channels": { ok: true, body } });
    const { container } = render(<ChannelsSection />);

    const dmStrip = await screen.findByTestId("channels-dm-strip");
    expect(dmStrip.textContent).toContain("私信默认直连：超级助理（小王）");
    expect(screen.getByTestId("channels-sleep-notice").textContent).toContain("电脑合盖休眠时暂停接单，唤醒后自动重连");

    expect(screen.getByTestId("channel-feishu").textContent).toContain("飞书 / Lark");
    expect(screen.getByTestId("channel-transport-feishu").textContent).toBe("WebSocket 长连接 · 免公网 IP");
    expect(screen.getByTestId("channel-transport-telegram").textContent).toBe("长轮询 · 免公网 IP");
    expect(screen.getByTestId("channel-transport-slack").textContent).toBe("Socket Mode · 免公网 IP");
    expect(container.textContent).not.toContain("kdna work Cloud");
  });

  it("renders 8-char pairing approval banner at top and executes approve (deliver: true) and reject flows", async () => {
    const futureExpiry = new Date(Date.now() + 12 * 60_000).toISOString();
    let current = multiChannelCatalog({
      feishu: {
        pending_pairings: [
          {
            id: "pair-feishu-1",
            code: "ABCD1234",
            channel: "feishu",
            sender_id: "ou_abc123",
            sender_name: "张三",
            preview: "帮我整理今天的会议纪要",
            created_at: new Date().toISOString(),
            expires_at: futureExpiry,
          },
        ],
      },
      telegram: {
        connected: true,
        status: "connected",
        identity: "@my_bot",
        pending_pairings: [
          {
            id: "pair-tg-2",
            code: "WXYZ-9876",
            channel: "telegram",
            sender_id: "tg_999",
            sender_name: "Stranger",
            preview: "hello?",
            created_at: new Date().toISOString(),
            expires_at: futureExpiry,
          },
        ],
      },
    });

    const calls = stubFetch({
      "/v1/channels": () => ({ ok: true, body: current }),
      "/v1/channels/feishu/pairing/approve": () => {
        current = multiChannelCatalog({
          feishu: { pending_pairings: [] },
          telegram: {
            connected: true,
            status: "connected",
            identity: "@my_bot",
            pending_pairings: current.channels[1].pending_pairings,
          },
        });
        return { ok: true, body: { ok: true, sender_id: "ou_abc123", delivered: true } };
      },
      "/v1/channels/telegram/pairing/reject": () => {
        current = multiChannelCatalog({
          feishu: { pending_pairings: [] },
          telegram: { connected: true, status: "connected", identity: "@my_bot", pending_pairings: [] },
        });
        return { ok: true, body: { ok: true } };
      },
    });

    render(<ChannelsSection />);
    const banner = await screen.findByTestId("channels-pending-pairings");
    expect(banner.textContent).toContain("待批准的配对请求 · 2");
    expect(screen.getByTestId("pairing-channel-pair-feishu-1").textContent).toContain("飞书 / Lark");
    expect(screen.getByTestId("pairing-code-pair-feishu-1").textContent).toBe("ABCD-1234");
    expect(screen.getByTestId("pairing-preview-pair-feishu-1").textContent).toContain("帮我整理今天的会议纪要");
    expect(screen.getByTestId("pairing-code-pair-tg-2").textContent).toBe("WXYZ-9876");

    fireEvent.click(screen.getByTestId("pairing-approve-pair-feishu-1"));
    await waitFor(() => {
      const approveCall = calls.find((c) => c.url.includes("/v1/channels/feishu/pairing/approve"));
      expect(approveCall?.body).toBe(
        JSON.stringify({ code: "ABCD1234", request_id: "pair-feishu-1", deliver: true }),
      );
    });
    await waitFor(() => expect(screen.queryByTestId("pairing-request-pair-feishu-1")).toBeNull());

    fireEvent.click(screen.getByTestId("pairing-reject-pair-tg-2"));
    await waitFor(() => {
      const rejectCall = calls.find((c) => c.url.includes("/v1/channels/telegram/pairing/reject"));
      expect(rejectCall?.body).toBe(JSON.stringify({ code: "WXYZ-9876", request_id: "pair-tg-2" }));
    });
    await waitFor(() => expect(screen.queryByTestId("channels-pending-pairings")).toBeNull());
  });

  it("toggles per-channel security mode and local Soul KDNA policy via POST /v1/channels/{name}/policy", async () => {
    let current = multiChannelCatalog();
    const calls = stubFetch({
      "/v1/channels": () => ({ ok: true, body: current }),
      "/v1/channels/feishu/policy": () => ({ ok: true, body: { ok: true } }),
    });

    render(<ChannelsSection />);
    await screen.findByTestId("channel-policy-feishu");
    expect(screen.getByTestId("channel-soul-note-feishu").textContent).toContain("不会上传聊天平台");

    fireEvent.click(screen.getByTestId("channel-dm-policy-allowlist-feishu"));
    await waitFor(() => {
      const call = calls.find((c) => c.url.includes("/v1/channels/feishu/policy"));
      expect(call?.body).toBe(JSON.stringify({ dm_policy: "allowlist" }));
    });

    current = multiChannelCatalog({ feishu: { dm_policy: "allowlist", soul_policy: "mute_soul" } });
    fireEvent.click(screen.getByTestId("channel-soul-policy-mute-feishu"));
    await waitFor(() => {
      const policyCalls = calls.filter((c) => c.url.includes("/v1/channels/feishu/policy"));
      expect(policyCalls[policyCalls.length - 1]?.body).toBe(JSON.stringify({ soul_policy: "mute_soul" }));
    });
    expect(screen.getByTestId("channel-soul-note-feishu").textContent).toContain("远程静默");
  });

  it("shows 3-step inline setup hints and supports optional proxy_url on Telegram connect", async () => {
    const calls = stubFetch({
      "/v1/channels": { ok: true, body: multiChannelCatalog() },
      "/v1/channels/telegram/connect": { ok: true, body: { ok: true, account: "@proxy_bot" } },
      "/v1/channels/telegram/probe": {
        ok: true,
        body: { ok: true, identity: "@proxy_bot", reason: "", message: "", detail: "", transport: "listening", checked_at: "" },
      },
    });

    render(<ChannelsSection />);
    fireEvent.click(await screen.findByTestId("channel-connect-telegram"));
    const steps = screen.getByTestId("channel-quick-steps-telegram");
    expect(steps.textContent).toContain("@BotFather");
    expect(steps.textContent).toContain("代理");
    expect(steps.textContent).toContain("8 位配对码");

    fireEvent.change(screen.getByTestId("channel-field-telegram-bot_token"), {
      target: { value: "999:TOKEN" },
    });
    fireEvent.change(screen.getByTestId("channel-field-telegram-proxy_url"), {
      target: { value: "http://127.0.0.1:7890" },
    });
    fireEvent.submit(screen.getByTestId("channel-wizard-telegram"));

    await waitFor(() => {
      const connect = calls.find((c) => c.url.includes("/v1/channels/telegram/connect"));
      expect(connect?.body).toBe(
        JSON.stringify({ fields: { bot_token: "999:TOKEN", proxy_url: "http://127.0.0.1:7890" } }),
      );
    });
  });

  it("localizes all Feishu/Telegram/Slack wizard fields and shows crisp 已连接 when identity is omitted", async () => {
    const body = multiChannelCatalog({
      feishu: {
        connected: false,
        status: "disconnected",
        identity: "",
        required_fields: [
          {
            key: "app_id",
            label: "App ID",
            secret: false,
            required: true,
            help: "From Feishu / Lark Open Platform → Credentials & Basic Info.",
            placeholder: "cli_a1b2c3d4…",
          },
          {
            key: "app_secret",
            label: "App Secret",
            secret: true,
            required: true,
            help: "App Secret from Credentials & Basic Info (stored encrypted locally).",
            placeholder: "••••••••",
          },
        ],
        optional_fields: [
          {
            key: "domain",
            label: "Platform domain (advanced)",
            secret: false,
            required: false,
            help: "Use 'feishu' (open.feishu.cn, default) or 'lark' (open.larksuite.com).",
            placeholder: "feishu",
          },
          ADVANCED,
        ],
        instructions: ["Open Feishu Open Platform and create a Custom App."],
      },
      telegram: {
        optional_fields: [
          {
            key: "proxy_url",
            label: "Proxy URL (optional)",
            secret: false,
            required: false,
            help: "Optional HTTP or SOCKS5 proxy URL for Telegram API (e.g. http://127.0.0.1:7890).",
            placeholder: "http://127.0.0.1:7890",
          },
          ADVANCED,
        ],
      },
      slack: {
        connected: true,
        status: "connected",
        identity: "",
      },
    });
    stubFetch({ "/v1/channels": { ok: true, body } });
    render(<ChannelsSection />);

    // Connected channel with no identity shows crisp "已连接", never "服务端没报身份"
    const slackStatus = await screen.findByTestId("channel-status-slack");
    expect(slackStatus.textContent).toBe("已连接");
    expect(slackStatus.textContent).not.toContain("服务端没报身份");

    // Telegram wizard prefers localized zh labels/help over English backend strings
    fireEvent.click(screen.getByTestId("channel-connect-telegram"));
    fireEvent.click(screen.getByTestId("channel-advanced-toggle-telegram"));
    const tgWizard = screen.getByTestId("channel-wizard-telegram").textContent || "";
    expect(tgWizard).toContain("机器人令牌（Bot Token）");
    expect(tgWizard).toContain("代理地址（可选）");
    expect(tgWizard).toContain("预允许的用户 ID（高级）");
    expect(tgWizard).not.toContain("Proxy URL (optional)");
    expect(tgWizard).not.toContain("From @BotFather — the only field you need.");
    expect(tgWizard).not.toContain("Optional HTTP or SOCKS5");
    expect(tgWizard).not.toContain("Allowed user IDs");
    expect(tgWizard).not.toContain("Open Telegram.");

    // Feishu wizard localizes required & advanced fields with zero raw English leaks
    fireEvent.click(screen.getByTestId("channel-connect-feishu"));
    fireEvent.click(screen.getByTestId("channel-advanced-toggle-feishu"));
    const feishuWizard = screen.getByTestId("channel-wizard-feishu").textContent || "";
    expect(feishuWizard).toContain("凭证与基础信息");
    expect(feishuWizard).toContain("平台域名（高级）");
    expect(feishuWizard).toContain("预允许的用户 ID（高级）");
    expect(feishuWizard).not.toContain("Credentials & Basic Info");
    expect(feishuWizard).not.toContain("Platform domain (advanced)");
    expect(feishuWizard).not.toContain("Open Feishu Open Platform");
  });
});
