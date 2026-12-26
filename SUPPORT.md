# Support & Maintenance Policy

KDNA Work is maintained by the **AIKDNA** core team alongside our open `.kdna` protocol toolchain and our commercial mobile flagship (`aikdna` iOS). To keep quality high and response times honest, we publish explicit platform support tiers and scope boundaries.

---

## Platform Support Tiers

| Tier | Platforms | Support Level | Distribution |
| :--- | :--- | :--- | :--- |
| **Primary desktop target** | **macOS Apple Silicon (`arm64`), 13.5 or later** | Maintainer testing and priority bug triage | [Run from source](README.md#run-from-source) or check for a signed, notarized installer on [GitHub Releases](https://github.com/aikdna/kdna-work/releases). |
| **Community source builds** | **macOS Intel (`x86_64`), Linux, and Windows** | Community bug reports and build fixes are welcome | [Source setup](README.md#run-from-source) |

---

## Where to Get Help

- **Bug Reports & Feature Discussions**: Open an issue on [`github.com/aikdna/kdna-work/issues`](https://github.com/aikdna/kdna-work/issues). Include your OS/architecture, KDNA Work version or commit SHA, whether you are running in local standalone mode or signed in, and minimal reproduction steps.
- **Security Vulnerabilities**: **Do not open a public issue.** Follow the private disclosure instructions in [`SECURITY.md`](SECURITY.md).
- **`.kdna` Container Spec / CLI / MCP Issues**: Report directly in the owning repository:
  - Specification & Core/Read libraries → [`aikdna/kdna`](https://github.com/aikdna/kdna)
  - CLI (`@aikdna/kdna-cli`) → [`aikdna/kdna-cli`](https://github.com/aikdna/kdna-cli)
  - Agent Skills & MCP Server → [`aikdna/kdna-skills`](https://github.com/aikdna/kdna-skills)
- **Lightweight `KDNA Reader` App**: See [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) and [`aikdna.com`](https://aikdna.com) / [`aikdna.cn`](https://aikdna.cn).

---

## Scope Boundaries (What Is Out of Scope)

To prevent KDNA Work from bloating into a hard-to-maintain generic chat platform, the following requests are **out of scope** for this repository and will generally be closed politely:

1. **Multi-tenant cloud SaaS hosting, team RBAC, or enterprise SSO**: KDNA Work is architected as a single-user, local-first desktop workstation with a single-owner local state directory.
2. **Bundled LLM credit reselling or provider billing support**: Today KDNA Work connects to user-configured model providers or local Ollama; please contact your chosen model provider for API billing, quotas, or model outages.
3. **Third-party plugin marketplaces**: Tool extensibility goes through standard **[MCP](https://modelcontextprotocol.io/)** servers and portable **`.kdna`** judgment files rather than a bespoke plugin store.
4. **Unscoped generic chat-wrapper chrome**: We prioritize reliable file/Office execution, judgment provenance, safety isolation, and `.kdna` authoring quality over cosmetic chat gimmicks.

---

## Contributing

Before opening a pull request, read [`CONTRIBUTING.md`](CONTRIBUTING.md) and ensure:
- Backend tests (`pytest`), frontend checks (`tsc --noEmit && npm test`), and `python3 scripts/check_public_surface.py` pass locally.
- Changes stay focused on a single bug or well-scoped improvement (for large features, open a discussion issue first so we can align on scope).
