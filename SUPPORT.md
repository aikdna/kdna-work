# Support & Maintenance Policy

KDNA Work is maintained by the **AIKDNA** core team alongside our open `.kdna` protocol toolchain and our commercial mobile flagship (`aikdna` iOS). To keep quality high and response times honest, we publish explicit platform support tiers and scope boundaries.

---

## Platform Support Tiers

| Tier | Platforms | Support Level | Distribution |
| :--- | :--- | :--- | :--- |
| **Tier 1 — Official Maintainer Support** | **macOS Apple Silicon (`arm64`)** | Maintainer-tested, automated CI, Apple Developer ID signed & notarized installers, priority bug triage | [GitHub Releases](https://github.com/aikdna/kdna-work/releases) (DMG + minisign update feed) |
| **Tier 2 — Community-Supported Source Builds** | **macOS Intel (`x86_64`) · Linux · Windows** | Buildable from source; community bug reports and clean PRs are welcome, but no maintainer SLA or official signed binaries while Tier-1 macOS and `aikdna` Mobile ship | Build from source (`README.md`) |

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
2. **Bundled LLM credit reselling or provider billing support**: Today KDNA Work is BYO-LLM; please contact your chosen LLM provider for API billing, quotas, or model outages.
3. **Third-party plugin marketplaces**: Tool extensibility goes through standard **[MCP](https://modelcontextprotocol.io/)** servers and portable **`.kdna`** judgment files rather than a bespoke plugin store.
4. **Unscoped generic chat-wrapper chrome**: We prioritize reliable file/Office execution, judgment provenance, safety isolation, and `.kdna` authoring quality over cosmetic chat gimmicks.

---

## Contributing

Before opening a pull request, read [`CONTRIBUTING.md`](CONTRIBUTING.md) and ensure:
- Backend tests (`pytest`), frontend checks (`tsc --noEmit && npm test`), and `python3 scripts/check_public_surface.py` pass locally.
- Changes stay focused on a single bug or well-scoped improvement (for large features, open a discussion issue first so we can align on scope).
