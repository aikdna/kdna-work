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

    const feishu = screen.getByTestId("channel-unsupported-feishu");
    expect(feishu.querySelector("button")).toBeNull(); // no door that doesn't open
    expect(screen.getByTestId("channel-unsupported-email").querySelector("button")).toBeNull();
    expect(screen.getByText("还没做——不给假入口。")).toBeTruthy();
    expect(screen.getByText("只能发，收不到回复。")).toBeTruthy();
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
    // …and the copyable instructions + official link ride next to the box
    expect(screen.getByTestId("channel-steps-telegram").textContent).toContain("Open Telegram.");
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
