import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConnectSetup } from "../ManageTabs";
import { initI18n } from "../../i18n";
import type { Connector } from "../../api";

initI18n(); // zh default — the test reads the strings the user actually sees

// 邮件向导 2026-09-20 第二单（设计 §4.4）—— the desktop half of "7 字段 → 1 步":
//   · the user is asked for the address and the app password, and nothing else;
//   · the servers are DETECTED from the address (the server does the lookup, not the client);
//   · an unrecognized domain opens the host/port block by itself instead of the client inventing
//     a server — and the mailbox says out loud that it cannot receive replies.
// The field list, the fold, the auto-fill and the honest note all arrive in the connector payload.

const EMAIL: Connector = {
  name: "email",
  title: "Email (IMAP)",
  icon: "✉",
  blurb: "Read, search, and send mail.",
  auth: "app_password",
  two_way: false,
  channels: false,
  available: true,
  autofill: true,
  one_way_note:
    "Send only: this mailbox can send mail and read what is already there, but replies come to your inbox in the mail app, not here.",
  fields: [
    { key: "address", label: "Email address", secret: false, required: true, help: "", placeholder: "you@gmail.com" },
    { key: "app_password", label: "App password", secret: true, required: true, help: "Not your account password.", placeholder: "" },
    { key: "display_name", label: "Display name (advanced)", secret: false, required: false, advanced: true, help: "", placeholder: "" },
    { key: "imap_host", label: "IMAP host (advanced)", secret: false, required: false, advanced: true, help: "", placeholder: "imap.example.com" },
    { key: "imap_port", label: "IMAP port (advanced)", secret: false, required: false, advanced: true, help: "", placeholder: "993" },
    { key: "smtp_host", label: "SMTP host (advanced)", secret: false, required: false, advanced: true, help: "", placeholder: "smtp.example.com" },
    { key: "smtp_port", label: "SMTP port (advanced)", secret: false, required: false, advanced: true, help: "", placeholder: "587" },
  ],
  instructions: ["Enter your mailbox address.", "Create an app password and paste it."],
  connected: false,
  account: null,
  enabled: false,
  brand_color: "#6b7280",
  logo: "email",
  allowed_users: [],
  tools: [],
  managed: false,
  managed_profile: false,
};

type Auto = { known: boolean; values?: Record<string, string>; note?: string };

function stubFetch(auto: Auto) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(String(url));
      if (String(url).includes("/autofill")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            supported: true,
            known: auto.known,
            values: auto.values || {},
            note: auto.note || "",
          }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) } as Response;
    }),
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("邮件向导 — 2 fields asked, 5 folded, servers detected", () => {
  it("asks for two fields, folds the five, and says it cannot receive replies", () => {
    stubFetch({ known: false });
    render(<ConnectSetup c={EMAIL} cloud={null} onConnected={() => {}} />);

    expect(screen.getByTestId("conn-field-email-address")).toBeTruthy();
    expect(screen.getByTestId("conn-field-email-app_password")).toBeTruthy();
    // the five that used to stand in front of the user are folded…
    for (const key of ["display_name", "imap_host", "imap_port", "smtp_host", "smtp_port"]) {
      expect(screen.queryByTestId(`conn-field-email-${key}`)).toBeNull();
    }
    // …their toggle says so, and the honest capability line is on screen.
    expect(screen.getByTestId("conn-advanced-toggle").textContent).toContain("高级选项");
    expect(screen.getByTestId("conn-one-way-note").textContent).toContain("只能发");
    // …and nothing is claimed about servers before an address exists (a wizard that says "domain
    // not recognized" to an empty box is the same bug as inventing a host).
    expect(screen.queryByTestId("conn-autofill")).toBeNull();
  });

  it("shows the servers the server detected — and keeps the fold shut", async () => {
    const calls = stubFetch({
      known: true,
      values: { imap_host: "imap.163.com", imap_port: "993", smtp_host: "smtp.163.com", smtp_port: "465" },
      note: "Servers detected for 163.com",
    });
    render(<ConnectSetup c={EMAIL} cloud={null} onConnected={() => {}} />);

    fireEvent.change(screen.getByTestId("conn-field-email-address"), {
      target: { value: "me@163.com" },
    });
    const line = await screen.findByTestId("conn-autofill");
    await waitFor(() => expect(line.textContent).toContain("imap.163.com"));
    expect(line.textContent).toContain("smtp.163.com");
    // known domain → nothing extra to decide
    expect(screen.queryByTestId("conn-field-email-imap_host")).toBeNull();
    // the GUI never guesses: the values came from the server endpoint
    await waitFor(() => expect(calls.some((u) => u.includes("/v1/connectors/email/autofill"))).toBe(true));
  });

  it("opens the host/port block by itself for a domain nobody recognizes", async () => {
    stubFetch({ known: false, values: {}, note: "No server preset for this domain" });
    render(<ConnectSetup c={EMAIL} cloud={null} onConnected={() => {}} />);

    // Half an address is not a verdict either.
    fireEvent.change(screen.getByTestId("conn-field-email-address"), {
      target: { value: "me@" },
    });
    await new Promise((r) => setTimeout(r, 350));
    expect(screen.queryByTestId("conn-field-email-imap_host")).toBeNull();
    fireEvent.change(screen.getByTestId("conn-field-email-address"), {
      target: { value: "me@unheard-of-company.example" },
    });
    // 负向对照 in the GUI: the fields the user must fill appear, and the client pastes no host.
    const imap = await screen.findByTestId("conn-field-email-imap_host");
    expect(screen.getByTestId("conn-field-email-smtp_host")).toBeTruthy();
    expect((imap as HTMLInputElement).value).toBe("");
    expect(screen.getByTestId("conn-advanced").textContent).not.toContain("unheard-of-company");
  });

  it("lets the user open the folded block on purpose (the capability is kept)", () => {
    stubFetch({ known: false });
    render(<ConnectSetup c={EMAIL} cloud={null} onConnected={() => {}} />);
    fireEvent.click(screen.getByTestId("conn-advanced-toggle"));
    expect(screen.getByTestId("conn-field-email-imap_host")).toBeTruthy();
    expect(screen.getByTestId("conn-field-email-display_name")).toBeTruthy();
  });
});
